<!-- LOVABLE:BEGIN -->
> [!IMPORTANT]
> This project is connected to [Lovable](https://lovable.dev). Avoid rewriting
> published git history — force pushing, or rebasing/amending/squashing commits
> that are already pushed — as it rewrites history on Lovable's side and the
> user will likely lose their project history.
>
> Commits you push to the connected branch sync back to Lovable and show up in
> the editor, so keep the branch in a working state.

## What Lovable manages

Rules outside this block are the project's own. Change the pieces below in
Lovable, not by hand. With the [Lovable MCP](https://mcp.lovable.dev)
connected, `send_message` asks Lovable to do it; otherwise ask the user to
use the editor.

- **Database.** Do not add or edit `supabase/migrations/` or `drizzle/`.
  Ask Lovable to change the schema.
- **Generated files.** Do not edit a file whose header says it is automatically
  generated.
- **AI gateway.** Keep model calls on Lovable's gateway, and keep
  `LOVABLE_API_KEY` out of browser code.
- **Connectors.** Lovable provides native connectors. `list_connectors` shows
  which are enabled; `get_connector_setup_url` only returns the dashboard link. When a
  connector is enabled, calls go through the connector gateway and need
  `LOVABLE_API_KEY`. When Lovable does not provide one, users can bring their
  own key and store it in Secrets.
- **Secrets.** Lovable manages them. Do not put secret values in the repo.
<!-- LOVABLE:END -->

## Project rules

- The whole editor lives in `src/features/presence/`: `types.ts` (config model), `validation.ts` (Discord limits), `activity.ts` (Discord payload + JSON export), `storage.ts` (prototype localStorage), `presence-api.ts` (backend integration layer), `components/` (UI). Why: the frontend must be liftable into the existing FastAPI Presence Service.
- All backend/Discord calls go through `presence-api.ts`, which reports `not_connected` until `VITE_PRESENCE_API_URL` is set; UI must never report a Discord publish that did not happen. Why: no backend in the prototype.
- Anything read from localStorage or a share link passes through `normalize.ts` first. Why: stored data is untrusted and the model will evolve.
- Editor content renders only after mount (client state from localStorage), so no storage reads during SSR. Why: avoids hydration mismatches.
