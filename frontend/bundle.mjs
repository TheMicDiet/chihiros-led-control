import { readFile, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { build, transform } from "esbuild";

const output = new URL("../custom_components/chihiros/www/chihiros-card.js", import.meta.url);

// Only include the HA translation entries reused by the card so backend config/service text stays out of the bundle.
const HA_ENTITY_KEYS = {
  button: ["calibrate_pump"],
  fan: ["fan"],
  light: ["red", "green", "blue", "white", "warm", "cool_white", "uv", "violet", "warm_white", "royal_blue"],
  number: ["fan_alert_temperature", "fan_start_temperature", "fan_stop_temperature", "heater_protection_temperature"],
  select: ["co2_master_light", "heater_mode"],
  sensor: [
    "estimated_power",
    "fan_ambient_temperature",
    "fan_humidity",
    "fan_temperature",
    "heater_configured_power",
    "heater_current_temperature",
  ],
  switch: [
    "acclimatization",
    "auto_mode",
    "co2_manual",
    "fan_eco_mode",
    "heater_automatic_power",
    "heater_backlight",
    "indicator_led",
    "pump_schedule",
    "temperature_protection",
  ],
  text: ["pump_liquid"],
};

const haTranslationsPlugin = {
  name: "ha-translations-subset",
  setup(build) {
    build.onLoad({ filter: /custom_components[/\\]chihiros[/\\]translations[/\\][^/\\]+\.json$/ }, async (args) => {
      const data = JSON.parse(await readFile(args.path, "utf8"));
      const subset = {};
      const exceptions = {};
      for (const key of ["fan_schedule_stale", "pump_color_not_saved", "pump_schedule_stale"]) {
        const entry = data.exceptions?.[key];
        if (entry !== undefined) exceptions[key] = entry;
      }
      if (Object.keys(exceptions).length) subset.exceptions = exceptions;
      const masterAddress = data.options?.step?.stirrer?.data?.master_address;
      if (masterAddress) {
        subset.options = { step: { stirrer: { data: { master_address: masterAddress } } } };
      }
      const entity = {};
      for (const [domain, keys] of Object.entries(HA_ENTITY_KEYS)) {
        const picked = {};
        for (const key of keys) {
          const entry = data.entity?.[domain]?.[key];
          if (entry !== undefined) picked[key] = entry;
        }
        if (Object.keys(picked).length) entity[domain] = picked;
      }
      if (Object.keys(entity).length) subset.entity = entity;
      return { contents: JSON.stringify(subset), loader: "json" };
    });
  },
};

const litCommentEndPlugin = {
  name: "lit-comment-end",
  setup(build) {
    // Lit 3.3.3's template scanner misses the alternate HTML comment terminator.
    // Patch the production module before bundling until Lit handles it upstream.
    build.onLoad({ filter: /[/\\]node_modules[/\\]lit-html[/\\]lit-html\.js$/ }, async ({ path }) => {
      const source = await readFile(path, "utf8");
      const original = "=/-->/g";
      const offset = source.indexOf(original);
      if (offset === -1 || offset !== source.lastIndexOf(original)) {
        throw new Error("Lit's comment scanner changed; revisit the lit-comment-end patch.");
      }
      return { contents: source.replace(original, "=/--!?>/g"), loader: "js" };
    });
  },
};

function splitTopLevelCssTemplate(body) {
  // Split a css`...` body on top-level ${...} rule interpolations (brace depth 0, outside strings/comments).
  // Return null if any ${...} appears inside a declaration block so inline value syntax is never mangled.
  const chunks = [];
  let braceDepth = 0;
  let quote = "";
  let inComment = false;
  let start = 0;
  for (let i = 0; i < body.length; i++) {
    const ch = body[i];
    const next = body[i + 1];
    if (inComment) {
      if (ch === "*" && next === "/") {
        inComment = false;
        i++;
      }
      continue;
    }
    if (quote) {
      if (ch === "\\") i++;
      else if (ch === quote) quote = "";
      continue;
    }
    if (ch === "/" && next === "*") {
      inComment = true;
      i++;
    } else if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (ch === "{") {
      braceDepth++;
    } else if (ch === "}") {
      braceDepth = Math.max(0, braceDepth - 1);
    } else if (ch === "$" && next === "{") {
      if (braceDepth !== 0) return null;
      chunks.push({ expr: false, text: body.slice(start, i) });
      let exprDepth = 1;
      let j = i + 2;
      for (; j < body.length && exprDepth > 0; j++) {
        if (body[j] === "{") exprDepth++;
        else if (body[j] === "}") exprDepth--;
      }
      if (exprDepth !== 0) return null;
      chunks.push({ expr: true, text: body.slice(i, j) });
      i = j - 1;
      start = j;
    }
  }
  chunks.push({ expr: false, text: body.slice(start) });
  return chunks;
}

async function minifyCssBody(body) {
  const chunks = splitTopLevelCssTemplate(body);
  if (!chunks) return body;
  const parts = await Promise.all(
    chunks.map(async ({ expr, text }) => {
      if (expr || !text.trim()) return expr ? text : "";
      const { code } = await transform(text, { loader: "css", minify: true });
      return code.trim();
    }),
  );
  return parts.join("");
}

const minifyTemplatesPlugin = {
  name: "minify-css-templates",
  setup(build) {
    build.onLoad({ filter: /frontend[/\\]src[/\\].*\.ts$/ }, async ({ path }) => {
      const source = await readFile(path, "utf8");
      if (!source.includes("css`")) return null;
      const matches = [...source.matchAll(/css`([^`\\]*(?:\\.[^`\\]*)*)`/g)];
      if (!matches.length) return null;
      const minified = await Promise.all(matches.map((match) => minifyCssBody(match[1])));
      let out = "";
      let cursor = 0;
      for (let i = 0; i < matches.length; i++) {
        const match = matches[i];
        out += source.slice(cursor, match.index);
        out += `css\`${minified[i]}\``;
        cursor = match.index + match[0].length;
      }
      out += source.slice(cursor);
      return { contents: out, loader: "ts" };
    });
  },
};

const { outputFiles: [bundle] } = await build({
  absWorkingDir: fileURLToPath(new URL(".", import.meta.url)),
  entryPoints: ["src/card.ts"],
  platform: "browser",
  target: "es2021",
  format: "esm",
  bundle: true,
  minify: true,
  legalComments: "eof",
  banner: { js: "// Generated by npm run build in frontend/. Do not edit." },
  plugins: [haTranslationsPlugin, litCommentEndPlugin, minifyTemplatesPlugin],
  write: false,
});

if (process.argv.includes("--check")) {
  const checkedIn = await readFile(output);
  if (!checkedIn.equals(bundle.contents)) {
    console.error("The Chihiros dashboard bundle is stale. Run npm run build in frontend/.");
    process.exitCode = 1;
  }
} else {
  await writeFile(output, bundle.contents);
}
