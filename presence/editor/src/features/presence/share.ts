// Share links carry the template in the URL hash: /editor#t=<base64url JSON>.
import { portableConfig } from "./activity";
import { normalizeConfig } from "./normalize";
import type { PresenceConfig } from "./types";

const PREFIX = "#t=";

export function encodeTemplate(config: PresenceConfig): string {
  const bytes = new TextEncoder().encode(JSON.stringify(portableConfig(config)));
  let bin = "";
  bytes.forEach((b) => {
    bin += String.fromCharCode(b);
  });
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function decodeTemplate(encoded: string): PresenceConfig | null {
  try {
    const b64 = encoded.replace(/-/g, "+").replace(/_/g, "/");
    const bin = atob(b64);
    const bytes = Uint8Array.from(bin, (c) => c.charCodeAt(0));
    const parsed: unknown = JSON.parse(new TextDecoder().decode(bytes));
    if (typeof parsed !== "object" || parsed === null) return null;
    return normalizeConfig(parsed);
  } catch {
    return null;
  }
}

export function buildShareUrl(config: PresenceConfig, origin: string): string {
  return `${origin}/editor${PREFIX}${encodeTemplate(config)}`;
}

export function readTemplateFromHash(hash: string): PresenceConfig | null {
  return hash.startsWith(PREFIX) ? decodeTemplate(hash.slice(PREFIX.length)) : null;
}
