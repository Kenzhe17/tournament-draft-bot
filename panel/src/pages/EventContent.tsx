import { useEffect, useRef, useState } from "react";
import { eventContentApi,
  type ContentEntry, type ContentGameStat,
} from "../api";
import {
  Badge, ConfirmDialog, DataTable, Drawer, EmptyState,
  IdText, PageHeader, Pagination, SearchInput,
  SectionCard, Select, Tabs, Toast,
} from "../components/ui";

const GAMES = [
  { id: "word", label: "Перепутанное слово" },
  { id: "krokodil", label: "Крокодил" },
  { id: "history_kz", label: "Қазақстан тарихы" },
];
const DIFFS = ["easy", "medium", "hard"];
const PAGE = 50;

interface EditState extends Partial<ContentEntry> {
  isNew?: boolean;
}

export default function EventContent() {
  const [games, setGames] = useState<ContentGameStat[]>([]);
  const [game, setGame] = useState("word");
  const [items, setItems] = useState<ContentEntry[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [q, setQ] = useState("");
  const [qApplied, setQApplied] = useState("");
  const [difficulty, setDifficulty] = useState("");
  const [category, setCategory] = useState("");
  const [showDisabled, setShowDisabled] = useState(true);
  const [categories, setCategories] = useState<string[]>([]);
  const [editing, setEditing] = useState<EditState | null>(null);
  const [err, setErr] = useState("");
  const [msg, setMsg] = useState("");
  const [toast, setToast] = useState<string | null>(null);
  const [importReport, setImportReport] = useState<Record<string, unknown> | null>(null);
  const [confirmDel, setConfirmDel] = useState<ContentEntry | null>(null);
  const [confirmImport, setConfirmImport] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  const stat = games.find(g => g.game === game);

  const loadGames = () =>
    eventContentApi.games().then(r => setGames(r.games))
      .catch(e => setErr(String(e)));

  const load = () => {
    setErr("");
    eventContentApi.entries(game, {
      q: qApplied, difficulty, category,
      enabled: showDisabled ? undefined : true,
      limit: PAGE, offset,
    }).then(r => { setItems(r.items); setTotal(r.total); })
      .catch(e => setErr(String(e)));
    eventContentApi.categories(game)
      .then(r => setCategories(r.categories)).catch(() => {});
  };

  useEffect(() => { loadGames(); }, []);
  useEffect(() => { setOffset(0); load(); },
    [game, qApplied, difficulty, category, showDisabled, offset]);

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setErr(""); setMsg(""); setToast(null);
    try { await fn(); setMsg(ok); setToast(ok); load(); loadGames(); }
    catch (e) { setErr(String(e)); }
  };

  const save = () => {
    if (!editing) return;
    const body: Record<string, unknown> = {
      category: editing.category ?? "",
      difficulty: editing.difficulty ?? "easy",
      enabled: editing.enabled ?? true,
    };
    if (game === "word") {
      body.word = editing.word;
      if (editing.accepted?.length) body.accepted = editing.accepted;
    } else if (game === "history_kz") {
      body.question = editing.question;
      body.answer = editing.answer;
      body.accepted = editing.accepted?.length
        ? editing.accepted : [editing.answer];
      body.source_refs = editing.source_refs?.length
        ? editing.source_refs : ["control_center"];
      if (editing.explanation) body.explanation = editing.explanation;
    } else {
      body.answer = editing.answer;
      body.clue = editing.clue;
      body.accepted = editing.accepted?.length
        ? editing.accepted : [editing.answer];
    }
    if (!editing.isNew && editing.id) {
      run(() => eventContentApi.patch(game, editing.id!, body), "Обновлено");
    } else {
      run(() => eventContentApi.upsert(game, body), "Создано");
    }
    setEditing(null);
  };

  const doExport = async () => {
    setErr(""); setMsg("");
    try {
      const data = await eventContentApi.export(game);
      const blob = new Blob([JSON.stringify(data, null, 1)],
        { type: "application/json" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `${game}_catalog.json`;
      a.click();
      URL.revokeObjectURL(a.href);
      setMsg("Экспортировано");
    } catch (e) { setErr(String(e)); }
  };

  const doImport = async (dryRun: boolean) => {
    const f = fileRef.current?.files?.[0];
    if (!f) { setErr("Выберите JSON-файл"); return; }
    setErr(""); setMsg(""); setImportReport(null);
    try {
      const text = await f.text();
      const parsed = JSON.parse(text);
      const entries = Array.isArray(parsed) ? parsed
        : (parsed.entries ?? parsed.items);
      if (!Array.isArray(entries)) {
        setErr("Файл должен содержать массив entries");
        return;
      }
      const version = parsed.content_version
        ?? parsed.version ?? "import";
      const r = await eventContentApi.importJson(game, {
        entries, version: String(version), replace: true,
        dry_run: dryRun,
      });
      setImportReport(r);
      if (dryRun) {
        setMsg(r.valid ? "Валидация пройдена" : "Ошибки валидации");
      } else {
        setMsg("Импорт выполнен");
        load(); loadGames();
      }
    } catch (e) { setErr(String(e)); }
  };

  const page = Math.floor(offset / PAGE);
  const pages = Math.max(1, Math.ceil(total / PAGE));

  return (
    <>
      <PageHeader title="Контент событий"
        subtitle="Каталоги заданий для ивентов — редактирование, валидация, импорт/экспорт" />
      {err && <div className="error-box">{err}</div>}
      {msg && <div className="notice">{msg}</div>}

      <SectionCard>
        <Tabs
          tabs={GAMES.map(g => ({
            id: g.id,
            label: `${g.label}${(() => {
              const s = games.find(x => x.game === g.id);
              return s ? ` — ${s.enabled}/${s.total}` : "";
            })()}`,
          }))}
          active={game} onChange={setGame} />
        {stat && (
          <div className="cc-muted cc-small" style={{ marginTop: 10 }}>
            версия: {stat.content_version || "—"} ({stat.source || "—"}) ·
            bundled: {stat.bundled_entries} записей v{stat.bundled_version} ·{" "}
            {Object.entries(stat.by_difficulty).map(([dd, c]) =>
              `${dd}: ${c.enabled}/${c.total}`).join(" · ")}
          </div>
        )}
      </SectionCard>

      <SectionCard title="Каталог" actions={
        <div className="cc-row" style={{ gap: 8, flexWrap: "wrap" }}>
          <button className="btn secondary" onClick={doExport}>Экспорт JSON</button>
          <button className="btn" onClick={() => setEditing({
            isNew: true, enabled: true, difficulty: "easy", category: "",
          })}>+ Запись</button>
        </div>}>
        <div className="cc-explorer-filters" style={{ marginBottom: 12 }}>
          <SearchInput value={q} onChange={setQ} placeholder="Поиск…"
            onEnter={() => setQApplied(q)} />
          <Select value={difficulty} onChange={setDifficulty}
            placeholder="Сложность"
            options={DIFFS.map(d => ({ value: d, label: d }))} />
          <Select value={category} onChange={setCategory}
            placeholder="Категория"
            options={categories.map(c => ({ value: c, label: c }))} />
          <label className="cc-muted cc-small">
            <input type="checkbox" checked={showDisabled}
              onChange={e => setShowDisabled(e.target.checked)} />
            {" "}показать отключённые</label>
          <span className="cc-muted cc-small">{total} записей</span>
        </div>
        <div className="cc-row" style={{ gap: 8, marginBottom: 8 }}>
          <input ref={fileRef} type="file" accept=".json" className="cc-input" style={{ width: "auto" }} />
          <button className="btn secondary" onClick={() => doImport(true)}>Проверить импорт</button>
          <button className="btn secondary" onClick={() => setConfirmImport(true)}>Импортировать</button>
        </div>
        {importReport && (
          <details className="cc-details">
            <summary className="cc-muted cc-small">Отчёт валидации импорта</summary>
            <pre className="mono cc-pre">
              {JSON.stringify(importReport, null, 1).slice(0, 4000)}
            </pre>
          </details>
        )}
      </SectionCard>

      <SectionCard padded={false}>
        <DataTable rows={items} keyOf={it => String(it.id)} dense
          empty={<EmptyState title="Нет записей"
            hint="Измените фильтры или добавьте новую запись." />}
          columns={[
            { key: "id", label: "ID", render: it => <IdText value={it.id} /> },
            { key: "main", label: game === "word" ? "Слово"
                : game === "history_kz" ? "Вопрос" : "Ответ",
              render: it => <>
                <div>{game === "word" ? it.word
                  : game === "history_kz" ? it.question : it.answer}</div>
                {(game === "krokodil" || game === "history_kz")
                  && it.accepted && it.accepted.length > 1 && (
                  <div className="cc-muted cc-small">
                    алиасы: {it.accepted.slice(1).join(", ")}</div>)}
              </> },
            { key: "sub", label: game === "krokodil" ? "Подсказка"
                : game === "history_kz" ? "Ответ" : "—",
              render: it => <span className="cc-muted cc-small">
                {game === "krokodil" ? it.clue?.slice(0, 90)
                  : game === "history_kz" ? it.answer : ""}</span> },
            { key: "category", label: "Категория" },
            { key: "difficulty", label: "Сложность",
              render: it => <Badge tone="info">{it.difficulty}</Badge> },
            { key: "enabled", label: "Статус",
              render: it => it.enabled
                ? <Badge tone="ok">вкл</Badge>
                : <Badge tone="muted">выкл</Badge> },
            { key: "actions", label: "", render: it => (
              <span className="cc-row" style={{ gap: 4 }} onClick={e => e.stopPropagation()}>
                <button className="btn secondary sm"
                  onClick={() => setEditing({ ...it, isNew: false })}>Изм.</button>
                <button className="btn secondary sm"
                  onClick={() => run(() => eventContentApi.toggle(game, it.id),
                    it.enabled ? "Отключено" : "Включено")}>
                  {it.enabled ? "Выкл" : "Вкл"}</button>
                <button className="btn secondary sm"
                  onClick={() => setConfirmDel(it)}>✕</button>
              </span>) },
          ]} />
        <Pagination page={page} pages={pages} total={total}
          onPage={p => setOffset(p * PAGE)} />
      </SectionCard>

      <Drawer open={!!editing} onClose={() => setEditing(null)}
        title={editing?.isNew ? "Новая запись" : `Запись: ${editing?.id}`}>
        {editing && (
          <div className="cc-form-grid">
            {game === "word" ? (
              <label className="cc-field">Слово
                <input className="cc-input" value={editing.word ?? ""}
                  onChange={e => setEditing({ ...editing, word: e.target.value })} /></label>
            ) : game === "history_kz" ? (
              <>
                <label className="cc-field">Вопрос
                  <input className="cc-input" value={editing.question ?? ""}
                    onChange={e => setEditing({ ...editing, question: e.target.value })} /></label>
                <label className="cc-field">Ответ
                  <input className="cc-input" value={editing.answer ?? ""}
                    onChange={e => setEditing({ ...editing, answer: e.target.value })} /></label>
                <label className="cc-field">Алиасы (через запятую)
                  <input className="cc-input" value={(editing.accepted ?? []).join(", ")}
                    onChange={e => setEditing({ ...editing,
                      accepted: e.target.value.split(",").map(s => s.trim()).filter(Boolean) })} /></label>
                <label className="cc-field">Объяснение (после ответа, необязательно)
                  <input className="cc-input" value={editing.explanation ?? ""}
                    onChange={e => setEditing({ ...editing, explanation: e.target.value })} /></label>
                <label className="cc-field">Источники (через запятую)
                  <input className="cc-input" value={(editing.source_refs ?? []).join(", ")}
                    onChange={e => setEditing({ ...editing,
                      source_refs: e.target.value.split(",").map(s => s.trim()).filter(Boolean) })} /></label>
              </>
            ) : (
              <>
                <label className="cc-field">Ответ
                  <input className="cc-input" value={editing.answer ?? ""}
                    onChange={e => setEditing({ ...editing, answer: e.target.value })} /></label>
                <label className="cc-field">Подсказка (без ответа!)
                  <input className="cc-input" value={editing.clue ?? ""}
                    onChange={e => setEditing({ ...editing, clue: e.target.value })} /></label>
                <label className="cc-field">Алиасы (через запятую)
                  <input className="cc-input" value={(editing.accepted ?? []).join(", ")}
                    onChange={e => setEditing({ ...editing,
                      accepted: e.target.value.split(",").map(s => s.trim()).filter(Boolean) })} /></label>
              </>
            )}
            <label className="cc-field">Категория
              <input className="cc-input" value={editing.category ?? ""}
                onChange={e => setEditing({ ...editing, category: e.target.value })} /></label>
            <label className="cc-field">Сложность
              <select className="cc-input" value={editing.difficulty}
                onChange={e => setEditing({ ...editing, difficulty: e.target.value })}>
                {DIFFS.map(d => <option key={d} value={d}>{d}</option>)}
              </select></label>
            <label className="cc-field">
              <input type="checkbox" checked={!!editing.enabled}
                onChange={e => setEditing({ ...editing, enabled: e.target.checked })} />
              {" "}включена</label>
          </div>
        )}
        <div className="cc-row" style={{ marginTop: 12, gap: 8 }}>
          <button className="btn" onClick={save}>Сохранить</button>
          <button className="btn secondary" onClick={() => setEditing(null)}>Отмена</button>
        </div>
      </Drawer>

      {confirmDel && (
        <ConfirmDialog open title={`Удалить запись ${confirmDel.id}?`}
          danger confirmLabel="Удалить"
          onConfirm={() => {
            const it = confirmDel; setConfirmDel(null);
            run(() => eventContentApi.remove(game, it.id), "Удалено");
          }}
          onClose={() => setConfirmDel(null)} />)}
      {confirmImport && (
        <ConfirmDialog open title="Заменить каталог импортом?"
          message="Все текущие записи будут заменены содержимым файла."
          confirmLabel="Импортировать"
          onConfirm={() => { setConfirmImport(false); doImport(false); }}
          onClose={() => setConfirmImport(false)} />)}
      <Toast message={toast} onDone={() => setToast(null)} />
    </>
  );
}
