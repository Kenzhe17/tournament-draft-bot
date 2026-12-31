import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Bookmark,
  Globe,
  LayoutGrid,
  LayoutTemplate,
  Lock,
  LogIn,
  LogOut,
  Pencil,
  RefreshCw,
  ShieldAlert,
} from "lucide-react";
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
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { buildExport } from "../activity";
import { copyText } from "../clipboard";
import {
  createPreset,
  deletePreset,
  getAutoSwitch,
  getDiscordLoginUrl,
  getEditorSession,
  getPresenceState,
  getPreset,
  listPresets,
  logout,
  publishPresence,
  saveAutoSwitch,
  stopPresence,
  updatePreset,
  type AutoSwitchSettings,
  type AutoSwitchUpdate,
  type EditorSession,
  type EditorTemplate,
  type PresenceStatus,
} from "../presence-api";
import { buildShareUrl, readTemplateFromHash } from "../share";
import { loadDraft, saveDraft } from "../storage";
import {
  MAX_PRESETS,
  defaultConfig,
  defaultSettings,
  type EditorSettings,
  type PresenceConfig,
  type Preset,
  type PresetVisibility,
} from "../types";
import { useEditorHistory } from "../use-editor-history";
import { hasErrors, validateConfig, type Errors } from "../validation";
import { ActivityDetailsCard, type Tool } from "./ActivityDetailsCard";
import { AutoSwitchCard } from "./AutoSwitchCard";
import { ImagesButtonsCard } from "./ImagesButtonsCard";
import { PresetsCard } from "./PresetsCard";
import { ProfilePreview } from "./ProfilePreview";
import { PublicPresetsDialog } from "./PublicPresetsDialog";
import { PublicPresetsPanel } from "./PublicPresetsPanel";
import { TemplatesCard } from "./TemplatesCard";
import { TextToolsDialog, type TextTab } from "./TextToolsDialog";
import { TimestampsDialog } from "./TimestampsDialog";

const PENDING_SHARE_KEY = "presence_pending_share";

const STEPS = [
  { title: "Подключите Discord", text: "Вход через Discord — в правом верхнем углу." },
  { title: "Оформите карточку", text: "Название, картинки, таймер и кнопки." },
  { title: "Сохраните", text: "Одна кнопка сохранит пресет и включит статус." },
];

// Стиль табов в духе сайта: активный — заливка primary (красный акцент).
const TAB_TRIGGER_CLASS =
  "rounded-lg px-4 font-semibold data-[state=active]:bg-primary data-[state=active]:text-primary-foreground data-[state=active]:shadow-none";
const MOBILE_TAB_TRIGGER_CLASS =
  "h-full flex-1 flex-col gap-1 rounded-none px-1 py-2 text-[10px] font-semibold data-[state=active]:bg-transparent data-[state=active]:text-primary data-[state=active]:shadow-none";

type NameDialog = { mode: "create" } | { mode: "rename"; id: string } | null;

export function EditorApp() {
  const { state, canUndo, canRedo, update, undo, redo, replace } = useEditorHistory({
    config: defaultConfig(),
    settings: defaultSettings(),
  });
  const { config, settings } = state;
  const [ready, setReady] = useState(false);
  const [anchor, setAnchor] = useState(0);
  const [presets, setPresets] = useState<Preset[]>([]);
  const [activePresetId, setActivePresetId] = useState<string | null>(null);
  const [presetMax, setPresetMax] = useState(MAX_PRESETS);
  const [presetBusy, setPresetBusy] = useState(false);
  const [showAll, setShowAll] = useState(false);
  const [tool, setTool] = useState<Tool | null>(null);
  const [nameDialog, setNameDialog] = useState<NameDialog>(null);
  const [presetName, setPresetName] = useState("");
  const [saveDialog, setSaveDialog] = useState<{
    name: string;
    visibility: PresetVisibility;
  } | null>(null);
  const [confirmUpdate, setConfirmUpdate] = useState<Preset | null>(null);
  const [presence, setPresence] = useState<PresenceStatus | null>(null);
  const [presenceBusy, setPresenceBusy] = useState(false);
  const [session, setSession] = useState<EditorSession | null>(null);
  const [autoSwitch, setAutoSwitch] = useState<AutoSwitchSettings | null>(null);
  const [autoBusy, setAutoBusy] = useState(false);
  const [autoError, setAutoError] = useState<string | null>(null);
  const hydrated = useRef(false);

  // Share-ссылка (#t=...): конфиг сохраняем как pending — после
  // готовности сессии предлагаем применить статус. Без сессии
  // уходим на Discord-авторизацию, pending дожидается возврата.
  const [tab, setTab] = useState("editor");
  const [sharePrompt, setSharePrompt] = useState<PresenceConfig | null>(null);
  const consumePendingShare = useCallback(() => {
    if (session?.status !== "ready") return;
    const raw = window.localStorage.getItem(PENDING_SHARE_KEY);
    if (!raw) return;
    let cfg: PresenceConfig;
    try {
      cfg = JSON.parse(raw) as PresenceConfig;
    } catch {
      window.localStorage.removeItem(PENDING_SHARE_KEY);
      return;
    }
    if (!session.user) {
      window.location.href = getDiscordLoginUrl();
      return;
    }
    window.localStorage.removeItem(PENDING_SHARE_KEY);
    setSharePrompt(cfg);
  }, [session]);
  useEffect(consumePendingShare, [consumePendingShare]);

  // Load the saved draft, presets and an optional shared template once, in the browser.
  // A shared link pasted while the editor is already open only changes the hash.
  useEffect(() => {
    const importFromHash = () => {
      if (!window.location.hash.startsWith("#t=")) return;
      const shared = readTemplateFromHash(window.location.hash);
      window.history.replaceState(null, "", window.location.pathname);
      if (shared) {
        try {
          window.localStorage.setItem(PENDING_SHARE_KEY, JSON.stringify(shared));
        } catch {
          /* quota/private mode — просто загружаем в редактор */
          update((s) => ({ ...s, config: shared }));
          setAnchor(Date.now());
        }
        consumePendingShare();
        toast.message("Ссылка на статус получена — применить его?");
      } else {
        toast.error("Ссылка на шаблон повреждена");
      }
    };
    if (!hydrated.current) {
      hydrated.current = true;
      replace(loadDraft());
      setAnchor(Date.now());
      importFromHash();
      setReady(true);
    }
    window.addEventListener("hashchange", importFromHash);
    return () => window.removeEventListener("hashchange", importFromHash);
  }, [replace, update, consumePendingShare]);

  useEffect(() => {
    if (ready && !saveDraft(state)) {
      toast.error("Не удалось сохранить черновик: хранилище браузера переполнено", {
        id: "draft-full",
      });
    }
  }, [ready, state]);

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

  const toPreset = useCallback(
    (p: {
      id: string;
      name: string;
      config: PresenceConfig;
      updatedAt: number;
      visibility?: PresetVisibility;
    }): Preset => ({
      id: p.id,
      name: p.name,
      config: p.config,
      updatedAt: p.updatedAt,
      visibility: p.visibility ?? "private",
    }),
    [],
  );

  const refreshAutoSwitch = useCallback(async () => {
    const r = await getAutoSwitch();
    if (r.ok) setAutoSwitch(r.settings);
    else if (r.error === "unauthorized") refreshSession();
    // Ошибки чтения не блокируют редактор — карточка просто не рисуется.
  }, [refreshSession]);

  const refreshPresets = useCallback(async (): Promise<boolean> => {
    const r = await listPresets();
    if (r.ok) {
      setPresets(r.presets.map(toPreset));
      setPresetMax(r.max);
      return true;
    }
    if (r.error === "unauthorized") refreshSession();
    else toast.error(r.message);
    return false;
  }, [toPreset, refreshSession]);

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
    else if (auth === "state") toast.error("Ссылка входа устарела — попробуйте ещё раз");
    else toast.error("Не удалось войти через Discord — попробуйте ещё раз");
  }, []);

  const user = session?.status === "ready" ? session.user : null;
  // Редактирование — любому участнику сервера (backend проверяет при
  // каждом защищённом действии; здесь дублируем для UX). Анонимы тоже
  // не редактируют.
  const canEdit = session?.status === "ready" && session.canEdit;
  const locked = !canEdit;

  // Серверные пресеты: загружаем при авторизованной сессии (просмотр
  // не требует member-check — его проверяет backend на каждую запись).
  const sessionKey = session?.status === "ready" ? (session.user?.id ?? "auth") : null;
  useEffect(() => {
    if (sessionKey === null) {
      setPresets([]);
      setActivePresetId(null);
      setAutoSwitch(null);
      return;
    }
    let cancelled = false;
    void listPresets().then((r) => {
      if (cancelled) return;
      if (r.ok) {
        setPresets(r.presets.map(toPreset));
        setPresetMax(r.max);
      } else if (r.error === "unauthorized") {
        refreshSession();
      } else {
        toast.error(r.message);
      }
    });
    void getPresenceState().then((s) => {
      if (!cancelled) setPresence(s);
    });
    void getAutoSwitch().then((r) => {
      if (cancelled) return;
      if (r.ok) setAutoSwitch(r.settings);
      else if (r.error === "unauthorized") refreshSession();
    });
    return () => {
      cancelled = true;
    };
  }, [sessionKey, toPreset, refreshSession]);

  const lockMessage = (): string => {
    if (session?.status === "error") {
      return "Не удалось связаться с сервисом Райз. Проверьте соединение.";
    }
    switch (session?.reason) {
      case "not_member":
        return "Вы не состоите на сервере r!z3 — редактирование доступно только участникам сервера.";
      case "no_boost":
        return "Редактирование доступно участникам сервера r!z3.";
      case "check_failed":
        return "Не удалось проверить доступ к редактированию. Попробуйте позже.";
      default:
        return "Войдите через Discord — редактирование доступно участникам сервера r!z3.";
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

  const stopCustomPresence = async () => {
    if (locked || presenceBusy) return;
    setPresenceBusy(true);
    try {
      const result = await stopPresence();
      if (result.ok) {
        setPresence((p) => (p ? { ...p, state: result.state } : p));
        toast.message("Статус остановлен");
        void getPresenceState().then(setPresence);
        void refreshAutoSwitch();
      } else {
        toast.error(result.message);
        if (result.reason === "unauthorized") refreshSession();
      }
    } finally {
      setPresenceBusy(false);
    }
  };

  const clear = () => {
    update((s) => ({ ...s, config: defaultConfig() }));
    setShowAll(false);
    setActivePresetId(null);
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

  const applyShared = async () => {
    const cfg = sharePrompt;
    if (!cfg) return;
    const r = await publishPresence(cfg, settings);
    if (r.ok) {
      update((s) => ({ ...s, config: cfg }));
      setSharePrompt(null);
      setPresence((p) => ({
        state: r.state,
        version: p?.version ?? 0,
        publishedVersion: p?.publishedVersion ?? null,
        lastError: null,
        sessionAt: p?.sessionAt ?? null,
        updatedAt: new Date().toISOString(),
        boostStatus: p?.boostStatus ?? null,
      }));
      toast.success("Статус из ссылки применён");
      void getPresenceState().then(setPresence);
    } else {
      toast.error(r.message || "Не удалось применить статус из ссылки");
      if (r.reason === "unauthorized") refreshSession();
    }
  };

  const loadSharedOnly = () => {
    const cfg = sharePrompt;
    if (!cfg) return;
    update((s) => ({ ...s, config: cfg }));
    setAnchor(Date.now());
    setSharePrompt(null);
    toast.message("Шаблон из ссылки загружен в редактор");
  };

  const copyJson = () => {
    if (!guard()) return;
    void copyText(
      JSON.stringify(buildExport(config, settings, Date.now()), null, 2),
      "JSON скопирован",
    );
  };

  const presetFail = (error: string, message: string) => {
    toast.error(message);
    if (error === "unauthorized") refreshSession();
  };

  const openSaveDialog = () => {
    if (presetBusy || presenceBusy) return;
    if (locked) {
      toast.error(lockMessage());
      return;
    }
    if (!guard()) return;
    const target = presets.find((p) => p.id === activePresetId);
    if (!target && presets.length >= presetMax) {
      toast.error(`Можно сохранить не больше ${presetMax} пресетов`);
      return;
    }
    setSaveDialog({
      name: (target?.name ?? config.name).trim().slice(0, 60),
      visibility: target?.visibility ?? "private",
    });
  };

  // Единый сценарий «Сохранить»: пресет (создание или обновление активного)
  // + установка статуса. Повторное нажатие обновляет тот же пресет —
  // дубликаты не создаются, т.к. activePresetId выставляется сразу после
  // успешного create/update.
  const confirmSaveAndInstall = async () => {
    if (!saveDialog || presetBusy) return;
    const name = saveDialog.name.trim();
    const visibility = saveDialog.visibility;
    if (!name) {
      toast.error("Введите название пресета");
      return;
    }
    if (locked) {
      toast.error(lockMessage());
      return;
    }
    if (!guard()) return;
    const target = presets.find((p) => p.id === activePresetId);
    if (!target && presets.length >= presetMax) {
      toast.error(`Можно сохранить не больше ${presetMax} пресетов`);
      return;
    }
    setPresetBusy(true);
    try {
      const now = Date.now();
      setAnchor(now);
      if (!saveDraft(state)) {
        toast.error("Не удалось сохранить: хранилище браузера переполнено");
        return;
      }
      let presetId: string;
      let presetTitle: string;
      if (target) {
        const update: Parameters<typeof updatePreset>[1] = {
          config,
          settings,
          visibility,
        };
        if (name !== target.name) update.name = name;
        const r = await updatePreset(target.id, update);
        if (!r.ok) {
          presetFail(r.error, r.message);
          return;
        }
        presetId = r.preset.id;
        presetTitle = r.preset.name;
        setPresets((prev) => prev.map((p) => (p.id === presetId ? toPreset(r.preset) : p)));
      } else {
        const r = await createPreset(name, config, settings, visibility);
        if (!r.ok) {
          presetFail(r.error, r.message);
          return;
        }
        presetId = r.preset.id;
        presetTitle = r.preset.name;
        await refreshPresets();
      }
      setActivePresetId(presetId);
      setSaveDialog(null);
      const result = await publishPresence(config, settings);
      if (result.ok) {
        setPresence((p) => ({
          state: result.state,
          version: p?.version ?? 0,
          publishedVersion: p?.publishedVersion ?? null,
          lastError: null,
          sessionAt: p?.sessionAt ?? null,
          updatedAt: new Date().toISOString(),
          boostStatus: p?.boostStatus ?? null,
        }));
        toast.success(
          result.state === "active"
            ? `«${presetTitle}» сохранён — статус обновлён в Discord`
            : `«${presetTitle}» сохранён — статус отправлен на публикацию`,
        );
        void getPresenceState().then(setPresence);
        void refreshAutoSwitch();
      } else {
        toast.error(`Пресет «${presetTitle}» сохранён, но статус не применился`, {
          description:
            result.message +
            (result.reason === "reauthorization_required"
              ? " Выйдите и войдите через Discord заново."
              : ""),
        });
        if (result.reason === "unauthorized") refreshSession();
      }
    } finally {
      setPresetBusy(false);
    }
  };

  const submitName = async () => {
    const name = presetName.trim();
    if (!name || nameDialog?.mode !== "rename" || presetBusy) return;
    setPresetBusy(true);
    try {
      const id = nameDialog.id;
      const r = await updatePreset(id, { name });
      if (!r.ok) {
        presetFail(r.error, r.message);
        return;
      }
      setPresets((prev) => prev.map((p) => (p.id === id ? toPreset(r.preset) : p)));
      toast.success("Пресет переименован");
      setNameDialog(null);
    } finally {
      setPresetBusy(false);
    }
  };

  const applyTemplate = (t: EditorTemplate) => {
    if (locked) {
      toast.error(lockMessage());
      return;
    }
    update((s) => ({ ...s, config: t.config }));
    setActivePresetId(null);
    setAnchor(Date.now());
    setShowAll(false);
    setTab("editor");
    toast.success(`Шаблон «${t.name}» загружен`);
  };

  const loadPreset = async (id: string) => {
    if (locked || presetBusy) return;
    setPresetBusy(true);
    try {
      const r = await getPreset(id);
      if (!r.ok) {
        presetFail(r.error, r.message);
        return;
      }
      update((s) => ({
        ...s,
        config: r.preset.config,
        settings: r.preset.settings ?? s.settings,
      }));
      setActivePresetId(id);
      setAnchor(Date.now());
      setShowAll(false);
      setTab("editor");
      toast.success(`Пресет «${r.preset.name}» загружен`);
    } finally {
      setPresetBusy(false);
    }
  };

  const askUpdatePreset = (id: string) => {
    if (locked || presetBusy) return;
    if (!guard()) return;
    const preset = presets.find((p) => p.id === id);
    if (preset) setConfirmUpdate(preset);
  };

  const confirmUpdatePreset = async () => {
    const preset = confirmUpdate;
    setConfirmUpdate(null);
    if (!preset || presetBusy) return;
    setPresetBusy(true);
    try {
      const r = await updatePreset(preset.id, { config, settings });
      if (!r.ok) {
        presetFail(r.error, r.message);
        return;
      }
      setPresets((prev) => prev.map((p) => (p.id === preset.id ? toPreset(r.preset) : p)));
      setActivePresetId(preset.id);
      toast.success(`Пресет «${preset.name}» обновлён`);
    } finally {
      setPresetBusy(false);
    }
  };

  const togglePresetVisibility = async (id: string, visibility: PresetVisibility) => {
    if (locked || presetBusy) return;
    setPresetBusy(true);
    try {
      const r = await updatePreset(id, { visibility });
      if (!r.ok) {
        presetFail(r.error, r.message);
        return;
      }
      setPresets((prev) => prev.map((p) => (p.id === id ? toPreset(r.preset) : p)));
      toast.success(
        visibility === "public"
          ? `«${r.preset.name}» теперь виден всем участникам сервера`
          : `«${r.preset.name}» снова приватный`,
      );
    } finally {
      setPresetBusy(false);
    }
  };

  const deletePresetById = async (id: string) => {
    if (locked || presetBusy) return;
    setPresetBusy(true);
    try {
      const r = await deletePreset(id);
      if (!r.ok) {
        presetFail(r.error, r.message);
        return;
      }
      setPresets((prev) => prev.filter((p) => p.id !== id));
      setActivePresetId((cur) => (cur === id ? null : cur));
      void refreshAutoSwitch();
      toast.message("Пресет удалён");
    } finally {
      setPresetBusy(false);
    }
  };

  const saveAutoSwitchSettings = async (update: AutoSwitchUpdate) => {
    if (locked || autoBusy) return;
    setAutoBusy(true);
    setAutoError(null);
    try {
      const r = await saveAutoSwitch(update);
      if (r.ok) {
        setAutoSwitch(r.settings);
        toast.success("Настройки автопереключения сохранены");
      } else {
        setAutoError(r.message);
        if (r.error === "unauthorized") refreshSession();
      }
    } finally {
      setAutoBusy(false);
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
          {/* Лого — иконка сервера r!z3 (self-hosted, без CDN-зависимости). */}
          <img
            src="/editor/server-icon.webp"
            alt=""
            width={32}
            height={32}
            className="size-8 shrink-0 rounded-lg border bg-surface object-cover"
          />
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
        <main className="mt-4">
          <Tabs value={tab} onValueChange={setTab} className="w-full">
            {/* ПК: вкладки сверху */}
            <div className="hidden overflow-x-auto pb-1 md:block">
              <TabsList className="h-11 w-max min-w-full justify-start rounded-xl border bg-card p-1">
                <TabsTrigger value="editor" className={TAB_TRIGGER_CLASS}>
                  Редактор
                </TabsTrigger>
                <TabsTrigger value="customs" className={TAB_TRIGGER_CLASS}>
                  Кастомки участников
                </TabsTrigger>
                <TabsTrigger value="templates" className={TAB_TRIGGER_CLASS}>
                  Шаблоны
                </TabsTrigger>
                <TabsTrigger value="presets" className={TAB_TRIGGER_CLASS}>
                  Мои пресеты{presets.length > 0 ? ` (${presets.length})` : ""}
                </TabsTrigger>
                {autoSwitch ? (
                  <TabsTrigger value="autoswitch" className={TAB_TRIGGER_CLASS}>
                    Автосмена
                  </TabsTrigger>
                ) : null}
              </TabsList>
            </div>

            <div className="pb-28 md:pb-0">
              <TabsContent value="editor" className="mt-4">
                <div className="grid grid-cols-[minmax(0,1fr)] items-start gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,320px)]">
                  <fieldset disabled={locked} className="m-0 min-w-0 space-y-4 border-0 p-0">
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
                      presenceState={presence?.state ?? null}
                      presenceBusy={presenceBusy || presetBusy}
                      patch={patch}
                      patchSettings={patchSettings}
                      actions={{
                        save: openSaveDialog,
                        stop: () => void stopCustomPresence(),
                        undo,
                        redo,
                        clear,
                        share,
                        copyJson,
                      }}
                    />
                  </fieldset>
                  <div className="min-w-0 space-y-4 lg:sticky lg:top-4">
                    <ProfilePreview config={config} anchor={anchor} user={user} />
                  </div>
                </div>
              </TabsContent>

              <TabsContent value="customs" className="mt-4">
                <fieldset disabled={locked} className="m-0 min-w-0 border-0 p-0">
                  <PublicPresetsPanel
                    settings={settings}
                    reloadKey={sessionKey}
                    onApplied={() => {
                      void getPresenceState().then(setPresence);
                      setTab("editor");
                    }}
                  />
                </fieldset>
              </TabsContent>

              <TabsContent value="templates" className="mt-4">
                <fieldset disabled={locked} className="m-0 min-w-0 max-w-3xl border-0 p-0">
                  <TemplatesCard onApply={applyTemplate} reloadKey={sessionKey} />
                </fieldset>
              </TabsContent>

              <TabsContent value="presets" className="mt-4">
                <fieldset disabled={locked} className="m-0 min-w-0 max-w-3xl border-0 p-0">
                  <PresetsCard
                    presets={presets}
                    activeId={activePresetId}
                    max={presetMax}
                    busy={presetBusy}
                    onCreate={openSaveDialog}
                    onLoad={(id) => void loadPreset(id)}
                    onUpdate={askUpdatePreset}
                    onRename={(id) => {
                      setPresetName(presets.find((p) => p.id === id)?.name ?? "");
                      setNameDialog({ mode: "rename", id });
                    }}
                    onDelete={(id) => void deletePresetById(id)}
                    onToggleVisibility={(id, v) => void togglePresetVisibility(id, v)}
                  />
                </fieldset>
              </TabsContent>

              {autoSwitch ? (
                <TabsContent value="autoswitch" className="mt-4">
                  <fieldset disabled={locked} className="m-0 min-w-0 max-w-3xl border-0 p-0">
                    <AutoSwitchCard
                      settings={autoSwitch}
                      presets={presets}
                      busy={autoBusy}
                      error={autoError}
                      onSave={(u) => void saveAutoSwitchSettings(u)}
                    />
                  </fieldset>
                </TabsContent>
              ) : null}
            </div>

            {/* Телефон: плавающая нижняя навигация в стиле карточек сайта */}
            <TabsList className="fixed inset-x-3 bottom-3 z-40 mb-[env(safe-area-inset-bottom)] flex h-16 items-stretch justify-around rounded-2xl border bg-card/95 p-1 shadow-xl backdrop-blur md:hidden">
              <TabsTrigger value="editor" className={MOBILE_TAB_TRIGGER_CLASS}>
                <Pencil className="size-5" />
                Редактор
              </TabsTrigger>
              <TabsTrigger value="customs" className={MOBILE_TAB_TRIGGER_CLASS}>
                <LayoutGrid className="size-5" />
                Кастомки
              </TabsTrigger>
              <TabsTrigger value="templates" className={MOBILE_TAB_TRIGGER_CLASS}>
                <LayoutTemplate className="size-5" />
                Шаблоны
              </TabsTrigger>
              <TabsTrigger value="presets" className={MOBILE_TAB_TRIGGER_CLASS}>
                <Bookmark className="size-5" />
                Пресеты
              </TabsTrigger>
              {autoSwitch ? (
                <TabsTrigger value="autoswitch" className={MOBILE_TAB_TRIGGER_CLASS}>
                  <RefreshCw className="size-5" />
                  Авто
                </TabsTrigger>
              ) : null}
            </TabsList>
          </Tabs>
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
      <AlertDialog
        open={sharePrompt !== null}
        onOpenChange={(o) => {
          if (!o) setSharePrompt(null);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Статус из ссылки</AlertDialogTitle>
            <AlertDialogDescription>
              По ссылке передан готовый статус. Применить его к вашему Discord?
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Отмена</AlertDialogCancel>
            <Button variant="outline" onClick={loadSharedOnly}>
              Только загрузить
            </Button>
            <AlertDialogAction onClick={() => void applyShared()}>Применить</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <PublicPresetsDialog
        open={tool === "presets"}
        ownPresets={presets}
        onClose={() => setTool(null)}
        onCopied={() => void refreshPresets()}
      />

      <AlertDialog open={confirmUpdate !== null} onOpenChange={(o) => !o && setConfirmUpdate(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Обновить пресет?</AlertDialogTitle>
            <AlertDialogDescription>
              Текущая конфигурация пресета «{confirmUpdate?.name}» будет заменена настройками
              редактора. Вернуть прежнюю версию не получится.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Отмена</AlertDialogCancel>
            <AlertDialogAction onClick={() => void confirmUpdatePreset()}>
              Обновить
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <Dialog
        open={saveDialog !== null}
        onOpenChange={(o) => {
          if (!o && !presetBusy) setSaveDialog(null);
        }}
      >
        <DialogContent className="max-w-sm">
          <form
            className="space-y-4"
            onSubmit={(e) => {
              e.preventDefault();
              void confirmSaveAndInstall();
            }}
          >
            <DialogHeader>
              <DialogTitle>Сохранить статус</DialogTitle>
              <DialogDescription>
                Карточка сохранится пресетом и сразу установится как активный статус.
              </DialogDescription>
            </DialogHeader>
            <Input
              autoFocus
              aria-label="Имя пресета"
              placeholder="Например: Турнир"
              maxLength={60}
              value={saveDialog?.name ?? ""}
              onChange={(e) => setSaveDialog((d) => (d ? { ...d, name: e.target.value } : d))}
            />
            <div
              className="grid grid-cols-2 gap-2"
              role="radiogroup"
              aria-label="Видимость пресета"
            >
              {(
                [
                  { value: "private", label: "Только для меня", icon: Lock },
                  { value: "public", label: "Для всех", icon: Globe },
                ] as const
              ).map(({ value, label, icon: Icon }) => {
                const active = saveDialog?.visibility === value;
                return (
                  <button
                    key={value}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    disabled={presetBusy}
                    onClick={() => setSaveDialog((d) => (d ? { ...d, visibility: value } : d))}
                    className={`flex items-center justify-center gap-1.5 rounded-lg border px-3 py-2 text-sm font-semibold transition-colors ${
                      active
                        ? "border-primary bg-primary/10 text-primary"
                        : "bg-surface text-muted-foreground hover:bg-accent hover:text-foreground"
                    }`}
                  >
                    <Icon className="size-4" aria-hidden />
                    {label}
                  </button>
                );
              })}
            </div>
            <p className="text-xs text-muted-foreground">
              «Для всех» — пресет появится в разделе «Кастомки» для участников сервера.
            </p>
            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                onClick={() => setSaveDialog(null)}
                disabled={presetBusy}
              >
                Отмена
              </Button>
              <Button type="submit" disabled={presetBusy || !saveDialog?.name.trim()}>
                {presetBusy ? "Сохраняем…" : "Сохранить и установить"}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      <Dialog open={nameDialog !== null} onOpenChange={(o) => !o && setNameDialog(null)}>
        <DialogContent className="max-w-sm">
          <form
            className="space-y-4"
            onSubmit={(e) => {
              e.preventDefault();
              void submitName();
            }}
          >
            <DialogHeader>
              <DialogTitle>Переименовать пресет</DialogTitle>
              <DialogDescription>Введите новое имя пресета.</DialogDescription>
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
