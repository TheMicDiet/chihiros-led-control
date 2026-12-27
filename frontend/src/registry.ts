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
  listeners: Set<Listener>;
  subscription: Promise<() => void>;
}

const registries = new WeakMap<Connection, Registry>();

function createRegistry(home: HomeAssistant): Registry {
  const listeners = new Set<Listener>();
  const pending = new Map<string, Promise<string | null | undefined>>();
  const subscription = home.connection.subscribeMessage<{ data: RegistryEvent }>(({ data }) => {
    if (!listeners.size) return;
    const { entity_id: id, old_entity_id: old, action } = data;
    // Invalidate the previous owner immediately, even if a second rename or removal
    // supersedes this lookup before HA answers.
    if (old) pending.delete(old);
    for (const listener of listeners) listener(data);
    if (action === "remove") {
      pending.delete(id);
      return;
    }
    const lookup = home.callWS<{ device_id?: string | null }>({ type: "config/entity_registry/get", entity_id: id })
      .then((entity) => entity.device_id, () => undefined);
    pending.set(id, lookup);
    void lookup.then((deviceId) => {
      if (pending.get(id) !== lookup) return;
      pending.delete(id);
      if (deviceId) for (const listener of listeners) listener(data, deviceId);
    });
  }, { type: "subscribe_events", event_type: "entity_registry_updated" });
  return { listeners, subscription };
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
