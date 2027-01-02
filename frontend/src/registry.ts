import type { HomeAssistant } from "./ha";

type Connection = HomeAssistant["connection"];
interface RegistryEvent {
  action: "create" | "update" | "remove";
  entity_id: string;
  old_entity_id?: string;
  changes?: { device_id?: string | null };
}

type Listener = (event: RegistryEvent, deviceId?: string | null) => void;
interface Registry {
  home: HomeAssistant;
  listeners: Set<Listener>;
  subscription: Promise<() => void>;
}

const registries = new WeakMap<Connection, Registry>();

function createRegistry(initialHome: HomeAssistant): Registry {
  const listeners = new Set<Listener>();
  const pending = new Map<string, Promise<string | null | undefined>>();
  const registry: Registry = {
    home: initialHome,
    listeners,
    subscription: Promise.resolve(() => {}),
  };
  registry.subscription = initialHome.connection.subscribeMessage<{ data: RegistryEvent }>(({ data }) => {
    if (!listeners.size) return;
    const { entity_id: id, old_entity_id: old, action, changes } = data;
    // Invalidate the previous owner immediately, even if a second rename or removal
    // supersedes this lookup before HA answers.
    if (old) pending.delete(old);
    for (const listener of listeners) listener(data);
    if (action === "remove") {
      pending.delete(id);
      return;
    }
    const existing = registry.home.entities?.[id];
    const deviceChanged = changes !== undefined && "device_id" in changes;
    if (action === "update" && !old && !deviceChanged) {
      // A metadata event may arrive before hass.entities reflects a move or rename.
      if (pending.has(id)) return;
      if (existing?.platform && existing.platform !== "chihiros") return;
      if (existing?.device_id !== undefined) {
        if (existing.device_id) for (const listener of listeners) listener(data, existing.device_id);
        return;
      }
    }
    const lookup = registry.home.callWS<{ device_id?: string | null }>({ type: "config/entity_registry/get", entity_id: id })
      .then((entity) => entity.device_id, () => undefined);
    pending.set(id, lookup);
    void lookup.then((deviceId) => {
      if (pending.get(id) !== lookup) return;
      pending.delete(id);
      if (deviceId) for (const listener of listeners) listener(data, deviceId);
    });
  }, { type: "subscribe_events", event_type: "entity_registry_updated" });
  return registry;
}

export function syncRegistryHome(home: HomeAssistant): void {
  const registry = registries.get(home.connection);
  if (registry) registry.home = home;
}

export interface RegistrySubscription {
  connection: Connection;
  ready: Promise<() => void>;
  unsubscribe(): void;
}

export function watchRegistry(home: HomeAssistant, listener: Listener): RegistrySubscription {
  const connection = home.connection;
  let registry = registries.get(connection);
  if (!registry) {
    registry = createRegistry(home);
    registries.set(connection, registry);
  } else {
    registry.home = home;
  }
  const { listeners, subscription } = registry;
  listeners.add(listener);
  return {
    connection,
    ready: subscription,
    unsubscribe() {
      if (!listeners.delete(listener) || listeners.size) return;
      registries.delete(connection);
      void subscription.then((stop) => stop(), () => {});
    },
  };
}

export type ConfigEntryEvent = { type: string | null; entry: { domain: string } };
type ConfigEntryListener = (events: readonly ConfigEntryEvent[]) => void;
interface ConfigEntryRegistry {
  listeners: Set<ConfigEntryListener>;
  subscription: Promise<() => void>;
}

const configEntryRegistries = new WeakMap<Connection, ConfigEntryRegistry>();

export function watchConfigEntries(connection: Connection, listener: ConfigEntryListener): RegistrySubscription {
  let registry = configEntryRegistries.get(connection);
  if (!registry) {
    const listeners = new Set<ConfigEntryListener>();
    const subscription = connection.subscribeMessage<readonly ConfigEntryEvent[]>((events) => {
      if (!listeners.size) return;
      for (const cb of listeners) cb(events);
    }, { type: "config_entries/subscribe" });
    registry = { listeners, subscription };
    configEntryRegistries.set(connection, registry);
  }
  const { listeners, subscription } = registry;
  listeners.add(listener);
  return {
    connection,
    ready: subscription,
    unsubscribe() {
      if (!listeners.delete(listener) || listeners.size) return;
      configEntryRegistries.delete(connection);
      void subscription.then((stop) => stop(), () => {});
    },
  };
}

const entitiesByDeviceCache = new WeakMap<NonNullable<HomeAssistant["entities"]>, Map<string, Set<string>>>();

export function entitiesForDevice(
  entities: HomeAssistant["entities"],
  deviceId: string,
): ReadonlySet<string> | undefined {
  if (!entities) return undefined;
  let byDevice = entitiesByDeviceCache.get(entities);
  if (!byDevice) {
    byDevice = new Map();
    for (const id in entities) {
      const dev = entities[id]?.device_id;
      if (!dev) continue;
      let set = byDevice.get(dev);
      if (!set) {
        set = new Set();
        byDevice.set(dev, set);
      }
      set.add(id);
    }
    entitiesByDeviceCache.set(entities, byDevice);
  }
  return byDevice.get(deviceId);
}
