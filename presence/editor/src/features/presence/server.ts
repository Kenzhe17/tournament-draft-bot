import { isHttpsUrl } from "./validation";

// Invite link of the Райз Discord server. Both card buttons always lead here; members only
// choose the button text. If it is ever emptied, buttons have
// no destination and are left out of the Discord payload.
export const SERVER_INVITE_URL = "https://discord.gg/r-z3-1196165488565289012";

export function serverInviteUrl(): string | null {
  return isHttpsUrl(SERVER_INVITE_URL) ? SERVER_INVITE_URL : null;
}
