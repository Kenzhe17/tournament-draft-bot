import { createFileRoute, redirect } from "@tanstack/react-router";

// The editor is the only page of the app, so the home address opens it.
export const Route = createFileRoute("/")({
  beforeLoad: () => {
    throw redirect({ to: "/editor" });
  },
});
