import { createFileRoute } from "@tanstack/react-router";
import { EditorApp } from "@/features/presence/components/EditorApp";

const title = "r!z3 presence — редактор Rich Presence";
const description =
  "Настройте карточку активности Discord для сервера Райз: текст, таймер, картинки, кнопки и пресеты с живым предпросмотром.";

export const Route = createFileRoute("/editor")({
  head: () => ({
    meta: [
      { title },
      { name: "description", content: description },
      { property: "og:title", content: title },
      { property: "og:description", content: description },
      { property: "og:type", content: "website" },
      { name: "twitter:card", content: "summary_large_image" },
    ],
  }),
  component: EditorApp,
});
