import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { LogIn, LogOut, ShieldAlert } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { buildExport, toDiscordActivity } from "../activity";
import { copyText } from "../clipboard";
import {
  getDiscordLoginUrl,
  getEditorSession,
  logout,
  publishPresence,
  type EditorSession,
} from "../presence-api";
import { buildShareUrl, readTemplateFromHash } from "../share";
import { loadDraft, loadPresets, saveDraft, savePresets, type PresetStore } from "../storage";
import {
  MAX_PRESETS,
  defaultConfig,
  defaultSettings,
  type EditorSettings,
  type PresenceConfig,
  type Preset,
} from "../types";
import { useEditorHistory } from "../use-editor-history";
import { hasErrors, validateConfig, type Errors } from "../validation";
import { ActivityDetailsCard, type Tool } from "./ActivityDetailsCard";
import { ImagesButtonsCard } from "./ImagesButtonsCard";
import { PresetsCard } from "./PresetsCard";
import { ProfilePreview } from "./ProfilePreview";
import { MemberPresetsDialog } from "./MemberPresetsDialog";
import { TextToolsDialog, type TextTab } from "./TextToolsDialog";
import { TimestampsDialog } from "./TimestampsDialog";

const STEPS = [
  { title: "Подключите Discord", text: "Вход через Discord — в правом верхнем углу." },
  { title: "Оформите карточку", text: "Название, картинки, таймер и кнопки." },
  { title: "Сохраните", text: "Сохраните карточку и включите статус." },
];

type NameDialog = { mode: "create" } | { mode: "rename"; id: string } | null;

function newId(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `p-${Date.now()}-${Math.round(Math.random() * 1e6)}`;
}

export function EditorApp() {
  const { state, canUndo, canRedo, update, undo, redo, replace } = useEditorHistory({
    config: defaultConfig(),
    settings: defaultSettings(),
  });
  const { config, settings } = state;
  const [ready, setReady] = useState(false);
  const [anchor, setAnchor] = useState(0);
  const [store, setStore] = useState<PresetStore>({ presets: [], activeId: null });
  const [showAll, setShowAll] = useState(false);
  const [tool, setTool] = useState<Tool | null>(null);
  const [nameDialog, setNameDialog] = useState<NameDialog>(null);
  const [presetName, setPresetName] = useState("");
  const [session, setSession] = useState<EditorSession | null>(null);
  const hydrated = useRef(false);
  const storeRef = useRef(store);
  storeRef.current = store;

  // Load the saved draft, presets and an optional shared template once, in the browser.
  // A shared link pasted while the editor is already open only changes the hash.
  useEffect(() => {
    const importFromHash = () => {
      if (!window.location.hash.startsWith("#t=")) return;
      const shared = readTemplateFromHash(window.location.hash);
      window.history.replaceState(null, "", window.location.pathname);
      if (shared) {
        update((s) => ({ ...s, config: shared }));
        setAnchor(Date.now());
        toast.success("Шаблон из ссылки загружен");
      } else {
        toast.error("Ссылка на шаблон повреждена");
      }
    };
    if (!hydrated.current) {
      hydrated.current = true;
      replace(loadDraft());
      setStore(loadPresets());
      setAnchor(Date.now());
      importFromHash();
      setReady(true);
    }
    window.addEventListener("hashchange", importFromHash);
    return () => window.removeEventListener("hashchange", importFromHash);
  }, [replace, update]);

  useEffect(() => {
    if (ready && !saveDraft(state)) {
      toast.error("Не удалось сохранить черновик: хранилище браузера переполнено", {
        id: "draft-full",
      });
    }
  }, [ready, state]);

  const commitStore = useCallback((next: PresetStore): boolean => {
    if (!savePresets(next)) {
      toast.error("Не удалось сохранить пресеты: хранилище браузера переполнено");
      return false;
    }
    setStore(next);
    storeRef.current = next;
    return true;
  }, []);

  const patch = useCallback(
    (p: Partial<PresenceConfig>, key?: string) =>
      update((s) => ({ ...s, config: { ...s.config, ...p } }), key ?? null),
    [update],
  );
  const patchSettings = useCallback(
    (p: Partial<EditorSettings>, key?: string) =>
      update((s) => ({ ...s, settings: { ...s.settings, ...p } }), key ?? null),
    [update],
  );

  const allErrors = useMemo(() => validateConfig(config), [config]);
  const errors: Errors = useMemo(() => {
    if (showAll || config.name.trim()) return allErrors;
    // The "required" message for an untouched title waits until the first save attempt.
    const { name: _name, ...rest } = allErrors;
    return rest;
  }, [allErrors, showAll, config.name]);

  const guard = (): boolean => {
    if (!hasErrors(allErrors)) return true;
    setShowAll(true);
    toast.error("Исправьте отмеченные поля", {
      description: Object.values(allErrors)[0],
    });
    return false;
  };

  // Discord OAuth возвращает на /editor?auth=... — показываем результат один раз.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const auth = params.get("auth");
    if (!auth) return;
    window.history.replaceState(null, "", window.location.pathname);
    if (auth === "ok") toast.success("Discord подключён");
    else if (auth === "denied") toast.message("Вход через Discord отменён");
    else if (auth === "state")
      toast.error("Ссылка входа устарела — попробуйте ещё раз");
    else toast.error("Не удалось войти через Discord — попробуйте ещё раз");
  }, []);

  const refreshSession = useCallback(() => {
    let cancelled = false;
    void getEditorSession().then((s) => {
      if (!cancelled) setSession(s);
    });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => refreshSession(), [refreshSession]);

  const user = session?.status === "ready" ? session.user : null;
  // Редактирование — только активному бустеру (backend проверяет при каждом
  // защищённом действии; здесь дублируем для UX). Анонимы тоже не редактируют.
  const canEdit = session?.status === "ready" && session.canEdit;
  const locked = !canEdit;

  const lockMessage = (): string => {
    if (session?.status === "error") {
      return "Не удалось связаться с сервисом Райз. Проверьте соединение.";
    }
    switch (session?.reason) {
      case "not_member":
        return "Вы не состоите на сервере r!z3 — редактирование доступно только участникам сервера.";
      case "no_boost":
        return "Редактирование доступно только активным бустерам сервера r!z3.";
      case "check_failed":
        return "Не удалось проверить доступ к редактированию. Попробуйте позже.";
      default:
        return "Войдите через Discord — редактирование доступно только активным бустерам сервера r!z3.";
    }
  };

  const doLogout = async () => {
    await logout();
    setSession({
      status: "anonymous",
      user: null,
      canEdit: false,
      reason: "unauthenticated",
      membership: null,
    });
    toast.message("Вы вышли из аккаунта");
  };

  const save = async () => {
    if (locked) {
      toast.error(lockMessage());
      return;
    }
    if (!guard()) return;
    const now = Date.now();
    setAnchor(now);
    if (!saveDraft(state)) {
      toast.error("Не удалось сохранить: хранилище браузера переполнено");
      return;
    }
    const result = await publishPresence({ activity: toDiscordActivity(config, now), settings });
    if (result.ok) {
      toast.success("Статус отправлен в сервис Райз");
    } else if (result.reason === "not_connected") {
      toast.warning("Сохранено в этом браузере", {
        description:
          "Статус в Discord не обновлён: сервис Райз ещё не подключён к редактору.",
      });
    } else {
      toast.error("Сохранено в этом браузере, но статус в Discord не обновлён", {
        description: result.message,
      });
    }
  };

  const clear = () => {
    update((s) => ({ ...s, config: defaultConfig() }));
    setShowAll(false);
    commitStore({ presets: store.presets, activeId: null });
    toast.message("Поля очищены", { description: "Кнопка «Отменить» вернёт их обратно." });
  };

  const share = () => {
    if (!guard()) return;
    const hasUploads = Boolean(config.largeImage.upload || config.smallImage.upload);
    void copyText(
      buildShareUrl(config, window.location.origin),
      hasUploads
        ? "Ссылка скопирована. Загруженные картинки в ссылку не попадают."
        : "Ссылка на шаблон скопирована",
    );
  };

  const copyJson = () => {
    if (!guard()) return;
    void copyText(
      JSON.stringify(buildExport(config, settings, Date.now()), null, 2),
      "JSON скопирован",
    );
  };

  const openCreate = () => {
    if (!guard()) return;
    if (store.presets.length >= MAX_PRESETS) {
      toast.error(`Можно сохранить не больше ${MAX_PRESETS} пресетов`);
      return;
    }
    setPresetName(config.name.trim().slice(0, 60));
    setNameDialog({ mode: "create" });
  };

  const submitName = () => {
    const name = presetName.trim();
    if (!name || !nameDialog) return;
    if (nameDialog.mode === "create") {
      if (store.presets.length >= MAX_PRESETS) return;
      const preset: Preset = { id: newId(), name, config, updatedAt: Date.now() };
      if (commitStore({ presets: [...store.presets, preset], activeId: preset.id })) {
        toast.success(`Пресет «${name}» сохранён`);
      }
    } else {
      const id = nameDialog.id;
      if (
        commitStore({
          ...store,
          presets: store.presets.map((p) => (p.id === id ? { ...p, name } : p)),
        })
      ) {
        toast.success("Пресет переименован");
      }
    }
    setNameDialog(null);
  };

  const loadPreset = (id: string) => {
    const preset = store.presets.find((p) => p.id === id);
    if (!preset) return;
    update((s) => ({ ...s, config: preset.config }));
    commitStore({ ...store, activeId: id });
    setAnchor(Date.now());
    setShowAll(false);
    toast.success(`Пресет «${preset.name}» загружен`);
  };

  const updatePreset = (id: string) => {
    if (!guard()) return;
    const preset = store.presets.find((p) => p.id === id);
    if (!preset) return;
    if (
      commitStore({
        presets: store.presets.map((p) =>
          p.id === id ? { ...p, config, updatedAt: Date.now() } : p,
        ),
        activeId: id,
      })
    ) {
      toast.success(`Пресет «${preset.name}» обновлён`);
    }
  };

  const deletePreset = (id: string) => {
    if (
      commitStore({
        presets: store.presets.filter((p) => p.id !== id),
        activeId: store.activeId === id ? null : store.activeId,
      })
    ) {
      toast.message("Пресет удалён");
    }
  };

  const login = () => {
    window.location.href = getDiscordLoginUrl();
  };

  const textTab: TextTab = tool === "fonts" ? "fonts" : "combos";

  return (
    <div className="mx-auto w-full max-w-[1180px] px-3 py-4 sm:px-5 sm:py-6">
      <header className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-3 rounded-xl border bg-card px-3 py-2.5 sm:px-4">
        <div className="flex min-w-0 items-center gap-2.5">
          <span className="flex size-8 shrink-0 items-center justify-center rounded-lg border bg-surface text-sm font-bold text-primary">
            r!
          </span>
          <p className="truncate text-xl font-bold tracking-tight">
            r!z3 <span className="font-semibold text-primary italic">presence</span>
          </p>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          {user ? (
            <>
              <Button
                variant="outline"
                size="icon"
                aria-label="Выйти"
                title="Выйти"
                onClick={() => void doLogout()}
              >
                <LogOut />
              </Button>
              <Button variant="secondary" className="font-semibold">
                <span className="max-w-40 truncate">{user.displayName}</span>
              </Button>
            </>
          ) : (
            <Button className="shrink-0 font-semibold" onClick={login}>
              <LogIn />
              <span className="hidden sm:inline">Войти через Discord</span>
              <span className="sm:hidden">Войти</span>
            </Button>
          )}
        </div>
      </header>

      {session !== null && locked ? (
        <div className="mt-4 flex items-center gap-3 rounded-xl border bg-card px-4 py-3">
          <ShieldAlert className="size-4 shrink-0 text-primary" />
          <p className="text-sm text-muted-foreground">{lockMessage()}</p>
        </div>
      ) : null}

      <div className="mt-4 flex items-center justify-between gap-3 border-b pb-3">
        <h1 className="text-sm font-semibold">Редактор Rich Presence</h1>
        <p className="hidden text-xs text-muted-foreground sm:block">
          Своя карточка активности Discord
        </p>
      </div>

      <ol className="mt-4 hidden gap-3 md:grid md:grid-cols-3">
        {STEPS.map((step, i) => (
          <li
            key={step.title}
            className={`flex items-center gap-3 rounded-xl border bg-card px-4 py-3 ${i === 0 ? "border-primary/50" : ""}`}
          >
            <span
              className={`flex size-7 shrink-0 items-center justify-center rounded-md text-xs font-bold ${i === 0 ? "bg-primary text-primary-foreground" : "border bg-surface"}`}
            >
              {i + 1}
            </span>
            <div className="min-w-0">
              <p className="text-sm font-semibold">{step.title}</p>
              <p className="truncate text-[13px] text-muted-foreground">{step.text}</p>
            </div>
          </li>
        ))}
      </ol>

      {!ready ? (
        <p className="mt-10 text-center text-sm text-muted-foreground">Загружаем редактор…</p>
      ) : (
        <main className="mt-4 grid items-start gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,440px)]">
          <fieldset
            disabled={locked}
            className="m-0 min-w-0 space-y-4 border-0 p-0"
          >
            <ActivityDetailsCard
              config={config}
              errors={errors}
              patch={patch}
              onOpenTool={setTool}
            />
            <ImagesButtonsCard
              config={config}
              settings={settings}
              errors={errors}
              canUndo={canUndo}
              canRedo={canRedo}
              patch={patch}
              patchSettings={patchSettings}
              actions={{
                save: () => void save(),
                undo,
                redo,
                clear,
                savePreset: openCreate,
                share,
                copyJson,
              }}
            />
          </fieldset>
          <div className="min-w-0 space-y-4 lg:sticky lg:top-4">
            <ProfilePreview config={config} anchor={anchor} user={user} />
            <fieldset disabled={locked} className="m-0 border-0 p-0">
              <PresetsCard
              presets={store.presets}
              activeId={store.activeId}
              onCreate={openCreate}
              onLoad={loadPreset}
              onUpdate={updatePreset}
              onRename={(id) => {
                setPresetName(store.presets.find((p) => p.id === id)?.name ?? "");
                setNameDialog({ mode: "rename", id });
              }}
              onDelete={deletePreset}
              />
            </fieldset>
          </div>
        </main>
      )}

      <TextToolsDialog
        open={tool === "combos" || tool === "fonts"}
        tab={textTab}
        values={{ name: config.name, details: config.details, state: config.state }}
        onTabChange={setTool}
        onClose={() => setTool(null)}
        onApply={(field, text) => patch({ [field]: text })}
      />
      <TimestampsDialog open={tool === "timestamps"} onClose={() => setTool(null)} />
      <MemberPresetsDialog
        open={tool === "presets"}
        ownPresets={store.presets}
        onClose={() => setTool(null)}
        onApply={(preset, name) => {
          update((s) => ({ ...s, config: preset }));
          commitStore({ presets: store.presets, activeId: null });
          setAnchor(Date.now());
          setShowAll(false);
          setTool(null);
          toast.success(`Пресет «${name}» применён`);
        }}
      />

      <Dialog open={nameDialog !== null} onOpenChange={(o) => !o && setNameDialog(null)}>
        <DialogContent className="max-w-sm">
          <form
            className="space-y-4"
            onSubmit={(e) => {
              e.preventDefault();
              submitName();
            }}
          >
            <DialogHeader>
              <DialogTitle>
                {nameDialog?.mode === "rename" ? "Переименовать пресет" : "Новый пресет"}
              </DialogTitle>
              <DialogDescription>
                {nameDialog?.mode === "rename"
                  ? "Введите новое имя пресета."
                  : "Текущая карточка сохранится под этим именем."}
              </DialogDescription>
            </DialogHeader>
            <Input
              autoFocus
              aria-label="Имя пресета"
              placeholder="Например: Турнир"
              maxLength={60}
              value={presetName}
              onChange={(e) => setPresetName(e.target.value)}
            />
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setNameDialog(null)}>
                Отмена
              </Button>
              <Button type="submit" disabled={!presetName.trim()}>
                Сохранить
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

    </div>
  );
}
