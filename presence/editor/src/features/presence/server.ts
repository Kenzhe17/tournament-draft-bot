import { isHttpsUrl } from "./validation";

// Invite link of the Райз Discord server. Both card buttons always lead here; members only
// choose the button text. If it is ever emptied, buttons have
// no destination and are left out of the Discord payload.
export const SERVER_INVITE_URL = "https://discord.gg/wjrmDF9FUe";

export function serverInviteUrl(): string | null {
  return isHttpsUrl(SERVER_INVITE_URL) ? SERVER_INVITE_URL : null;
}
