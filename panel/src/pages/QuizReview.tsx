import { useCallback, useEffect, useMemo, useState } from "react";
import {
  quizReviewApi, QRPack, QRQuestionItem, QRQuestionDetail,
  QRCollection, QRTaxonomy,
} from "../api";

const TAX_RU: Record<string, string> = {
  classified: "классифицирован", format: "формат",
  subject: "субъект", difficulty: "сложность",
  language: "язык", confidence: "уверенность",
};

function TaxonomyBadges({ tax }: { tax?: QRTaxonomy }) {
  if (!tax || !tax.classified) {
    return tax ? <span className="ql-badge">без категории</span> : null;
  }
  return (<>
    {tax.primary_category &&
      <span className="ql-badge">{tax.primary_category}</span>}
    {tax.primary_topic &&
      <span className="ql-badge ql-badge--ok">{tax.primary_topic}</span>}
    {tax.format && tax.format !== "trivia" &&
      <span className="ql-badge ql-muted">{tax.format}</span>}
    {tax.confidence === "low" &&
      <span className="ql-badge ql-badge--err">low</span>}
  </>);
}

const PAGE = 50;
const STATUSES = ["pending", "approved", "rejected", "favorite",
  "later", "excluded"] as const;
const STATUS_RU: Record<string, string> = {
  pending: "Ожидает", approved: "Одобрено", rejected: "Отклонено",
  favorite: "Избранное", later: "Позже", excluded: "Исключено",
};
const VIEW_RU: Record<string, string> = {
  all: "Все вопросы", unique_playable: "Уникальные играбельные",
  first_batch: "Рекомендуемый batch", anime: "Аниме/манхва",
  memes: "Мемы и интернет", games: "Игры",
  mobile: "Мобильные игры", music: "Музыка",
  kz: "Казахстан и СНГ", flagged: "Флаги на проверку",
  unsupported: "Неподдерживаемые", awaiting: "Ожидают ревью",
  rejected: "Отклонённые",
};
const PLAY_RU: Record<string, string> = {
  playable: "✅ Играбельный", supported: "🟡 Поддерживается",
  unsupported: "❌ Не поддерживается", invalid: "⛔ Невалидный",
  pending: "⏳ Ожидает", runtime_blocked: "🛑 Runtime",
  not_validated: "— Не валидирован",
};

function fmtSize(b: number): string {
  if (!b) return "—";
  if (b > 1 << 20) return `${(b / (1 << 20)).toFixed(1)} МБ`;
  return `${Math.round(b / 1024)} КБ`;
}

function MediaView({ url, kind }: { url: string; kind: string }) {
  const [err, setErr] = useState(false);
  if (err) return <span className="ql-muted">[нет доступа]</span>;
  if (kind === "audio" || /\.(mp3|ogg|wav|m4a)(\?|$)/i.test(url))
    return <audio controls preload="none" src={url}
      onError={() => setErr(true)} className="ql-audio" />;
  if (kind === "video" || /\.(mp4|webm|mov)(\?|$)/i.test(url))
    return <video controls preload="none" src={url}
      onError={() => setErr(true)} className="ql-video" />;
  return <img src={url} loading="lazy" alt=""
    onError={() => setErr(true)} className="ql-img" />;
}

function QuestionCard({ q, topics, onCorrect }: {
  q: QRQuestionDetail;
  topics: Array<{ slug: string; label: string }>;
  onCorrect: (fields: Record<string, unknown>) => void;
}) {
  const [mode, setMode] = useState<"review" | "player">("review");
  const [reveal, setReveal] = useState(false);
  const [fixTopic, setFixTopic] = useState("");
  const mediaList = useMemo(() => Object.values(q.media || {}), [q]);
  const aKeys = new Set((q.answer_phase || [])
    .map(i => String(i.asset_key || "")));
  const qMedia = mediaList.filter(m => !aKeys.has(m.key));
  const aMedia = mediaList.filter(m => aKeys.has(m.key));
  const genVars = (q.wm2_variants?.generated || [])
    .flatMap(g => g.variants);
  return (
    <div className="qr-detail">
      <div className="qr-head">
        <b>{q.pack?.name}</b>
        <span className="ql-muted">#{q.ordinal} · {q.round_name}
          {q.theme_name ? ` / ${q.theme_name}` : ""}</span>
        {q.pack?.source_url &&
          <a href={q.pack.source_url} target="_blank" rel="noreferrer"
            className="ql-muted">источник</a>}
      </div>
      <div className="qr-mode">
        <button className={mode === "review" ? "ql-btn ql-btn--primary" : "ql-btn"}
          onClick={() => { setMode("review"); setReveal(false); }}>
          Ревью</button>
        <button className={mode === "player" ? "ql-btn ql-btn--primary" : "ql-btn"}
          onClick={() => { setMode("player"); setReveal(false); }}>
          Player preview</button>
        {mode === "player" && !reveal && (
          <button className="ql-btn ql-btn--primary"
            onClick={() => setReveal(true)}>Reveal</button>)}
        {mode === "player" && reveal && (
          <button className="ql-btn" onClick={() => setReveal(false)}>
            Скрыть</button>)}
        <span className={`ql-badge ${q.playable ? "ql-badge--ok" : "ql-badge--err"}`}>
          {PLAY_RU[q.admission_status] || q.admission_status}
        </span>
        {q.is_duplicate && <span className="ql-badge">дубликат</span>}
        <span className="ql-badge">{STATUS_RU[q.review_status] || q.review_status}</span>
        <TaxonomyBadges tax={q.taxonomy} />
      </div>
      {q.taxonomy && (
        <div className="ql-muted qr-tax">
          {q.taxonomy.primary_category || "—"}
          {q.taxonomy.primary_topic ? ` / ${q.taxonomy.primary_topic}` : ""}
          {q.taxonomy.format ? ` · ${q.taxonomy.format}` : ""}
          {q.taxonomy.subject ? ` · ${q.taxonomy.subject}` : ""}
          {q.taxonomy.difficulty && q.taxonomy.difficulty !== "unknown"
            ? ` · ${q.taxonomy.difficulty}` : ""}
          {q.taxonomy.language ? ` · ${q.taxonomy.language}` : ""}
          {q.taxonomy.confidence ? ` · ${q.taxonomy.confidence}` : ""}
          {q.taxonomy.source ? ` · src:${q.taxonomy.source}` : ""}
        </div>)}
      <div className="qr-taxfix">
        <select value={fixTopic}
          onChange={e => setFixTopic(e.target.value)}>
          <option value="">Топик: без изменений</option>
          {topics.map(t =>
            <option key={t.slug} value={t.slug}>{t.label}</option>)}
        </select>
        <button className="ql-btn" disabled={!fixTopic}
          onClick={() => {
            onCorrect({ primary_topic: fixTopic, classified: true,
              confidence: "high", source: "manual" });
            setFixTopic("");
          }}>Исправить топик</button>
      </div>
      <div className="qr-qtext">{q.text || q.text_preview}</div>
      {qMedia.length > 0 && (
        <div className="qr-media">
          {qMedia.map(m => <MediaView key={m.key} url={m.url}
            kind={String(m.kind)} />)}
        </div>)}
      {(mode === "review" || reveal) && (<>
        <div className="qr-answer">
          <div><b>Ответ:</b> {q.answer?.display || "—"}
            {q.answer?.kind ? <span className="ql-muted">
              {" "}({q.answer.kind})</span> : null}</div>
          {(q.answer?.aliases || []).length > 0 && (
            <div className="ql-muted">Aliases:
              {(q.answer?.aliases || []).join(" · ")}</div>)}
          {genVars.length > 0 && (
            <div className="ql-muted">WM-2 варианты:
              {genVars.slice(0, 20).join(" · ")}
              {genVars.length > 20 ? " …" : ""}</div>)}
        </div>
        {aMedia.length > 0 && (
          <div className="qr-media">
            {aMedia.map(m => <MediaView key={m.key} url={m.url}
              kind={String(m.kind)} />)}
          </div>)}
        {(q.explanation_text ||
          (Array.isArray(q.explanation) && q.explanation.length > 0)) && (
          <div className="qr-expl ql-muted">
            {q.explanation_text ||
             (q.explanation as Array<Record<string, unknown>>)
               .map(i => String(i.value || i.text || ""))
               .filter(Boolean).join(" ")}</div>)}
        {!q.playable && q.admission?.primary_reason && (
          <div className="qr-reason ql-muted">
            Причина: {q.admission.primary_reason}</div>)}
      </>)}
    </div>
  );
}

export default function QuizReview() {
  const [packs, setPacks] = useState<QRPack[]>([]);
  const [collections, setCollections] = useState<QRCollection[]>([]);
  const [items, setItems] = useState<QRQuestionItem[]>([]);
  const [total, setTotal] = useState(0);
  const [sel, setSel] = useState<QRQuestionDetail | null>(null);
  const [q, setQ] = useState("");
  const [packId, setPackId] = useState(0);
  const [status, setStatus] = useState("");
  const [playable, setPlayable] = useState("");
  const [media, setMedia] = useState("");
  const [dup, setDup] = useState("");
  const [collId, setCollId] = useState(0);
  const [view, setView] = useState("all");
  const [viewCounts, setViewCounts] = useState<Record<string,
    { questions: number; playable: number }>>({});
  const [imported, setImported] = useState("");
  const [offset, setOffset] = useState(0);
  const [selIds, setSelIds] = useState<Set<number>>(new Set());
  const [busy, setBusy] = useState(false);
  const [newColl, setNewColl] = useState("");
  // V3 taxonomy
  const [taxStats, setTaxStats] = useState<Awaited<
    ReturnType<typeof quizReviewApi.taxonomyStats>> | null>(null);
  const [taxTopic, setTaxTopic] = useState("");
  const [taxTopicData, setTaxTopicData] = useState<{
    label: string; total: number;
    questions: QRQuestionItem[] } | null>(null);
  const [taxQueue, setTaxQueue] = useState(false);
  const [taxQueueData, setTaxQueueData] = useState<{
    total: number; questions: Array<Record<string, unknown>> } | null>(
    null);
  const [bulkTopic, setBulkTopic] = useState("");

  const loadPacks = useCallback(() => {
    quizReviewApi.packs().then(r => setPacks(r.packs)).catch(() => {});
    quizReviewApi.collections().then(r =>
      setCollections(r.collections)).catch(() => {});
    quizReviewApi.views().then(r =>
      setViewCounts(r.views)).catch(() => {});
    quizReviewApi.taxonomyStats().then(setTaxStats).catch(() => {});
  }, []);

  const taxTopics = useMemo(() =>
    Object.entries(taxStats?.topics_meta || {}).map(([slug, m]) => ({
      slug, label: m.name,
    })), [taxStats]);

  const openTaxTopic = (slug: string) => {
    setTaxQueue(false);
    setTaxTopic(slug);
    quizReviewApi.taxonomyTopic(slug, 100).then(r =>
      setTaxTopicData({ label: r.label, total: r.total,
        questions: r.questions })).catch(() => {});
  };
  const openTaxQueue = () => {
    setTaxTopic(""); setTaxTopicData(null); setTaxQueue(true);
    quizReviewApi.taxonomyReviewQueue({ limit: 100 }).then(r =>
      setTaxQueueData(r)).catch(() => {});
  };
  const correctTax = async (ids: number[],
                           fields: Record<string, unknown>) => {
    await quizReviewApi.taxonomyCorrect(ids, fields);
    if (sel) quizReviewApi.question(sel.id).then(setSel).catch(() => {});
    loadQ(offset);
  };
  const bulkTaxTopic = async () => {
    if (!bulkTopic) return;
    if (!window.confirm(`Назначить топик «${bulkTopic}» по ТЕКУЩЕМУ фильтру (${total} вопросов)?`))
      return;
    await quizReviewApi.taxonomyCorrectBulk({
      fields: { primary_topic: bulkTopic, classified: true,
        confidence: "high", source: "manual_bulk" },
      pack_row_id: packId || undefined, q: q || undefined,
      review_status: status || undefined,
      playable: playable || undefined,
      topic: "", category: "",
    });
    loadQ(offset);
  };

  const loadQ = useCallback((off: number) => {
    setBusy(true);
    const p: Record<string, string | number | boolean | undefined> = {
      q, limit: PAGE, offset: off,
      pack_id: packId || undefined, review_status: status || undefined,
      playable: playable || undefined, media: media || undefined,
      is_duplicate: dup === "" ? undefined : dup === "1",
      collection_id: collId || undefined,
      view: view === "all" ? undefined : view,
      imported: imported || undefined,
    };
    quizReviewApi.questions(p).then(r => {
      setItems(r.items); setTotal(r.total); setOffset(off);
    }).catch(() => {}).finally(() => setBusy(false));
  }, [q, packId, status, playable, media, dup, collId, view, imported]);

  useEffect(loadPacks, [loadPacks]);
  useEffect(() => { loadQ(0); }, [loadQ]);

  const openQ = (id: number) => {
    quizReviewApi.question(id).then(setSel).catch(() => {});
  };
  const nav = (dir: number) => {
    const idx = items.findIndex(i => i.id === sel?.id);
    const next = items[idx + dir];
    if (next) openQ(next.id);
  };
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      if (e.key === "ArrowDown" || e.key === "j") { e.preventDefault(); nav(1); }
      if (e.key === "ArrowUp" || e.key === "k") { e.preventDefault(); nav(-1); }
    };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  });

  const act = async (ids: number[], st: string) => {
    if (!ids.length) return;
    if (!window.confirm(`Применить «${STATUS_RU[st] || st}» к ${ids.length} вопросам?`))
      return;
    await quizReviewApi.setStatus(ids, st);
    setSelIds(new Set()); loadQ(offset); if (sel) openQ(sel.id);
  };
  const bulkFiltered = async (st: string) => {
    if (!window.confirm(`Bulk «${STATUS_RU[st] || st}» по ТЕКУЩЕМУ фильтру (${total} вопросов)?`))
      return;
    await quizReviewApi.setStatusBulk({
      status: st, pack_id: packId || undefined, q: q || undefined,
      review_status: status || undefined, playable: playable || undefined,
      media: media || undefined,
      is_duplicate: dup === "" ? undefined : dup === "1",
    });
    loadQ(offset);
  };
  const addToColl = async () => {
    const ids = sel ? [sel.id] : [...selIds];
    if (!collId || !ids.length) return;
    await quizReviewApi.setCollectionItems(collId, ids, "add");
    loadPacks();
  };
  const mkColl = async () => {
    if (!newColl.trim()) return;
    const c = await quizReviewApi.createCollection(newColl.trim());
    setNewColl(""); setCollId(c.id); loadPacks();
  };

  const playablePacks = packs.filter(p => p.source_kind === "prod");
  const discPacks = packs.filter(p => p.source_kind !== "prod");

  return (
    <div className="qr-wrap">
      <div className="qr-left">
        <div className="qr-sec">
          <div className="qr-sec-t">Паки ({packs.length})</div>
          <div className="ql-scroll">
            {playablePacks.map(p => (
              <div key={p.id} className="qr-pack"
                onClick={() => { setPackId(p.id); setCollId(0); }}>
                <div className="qr-pack-n">{p.name}</div>
                <div className="ql-muted">
                  prod · {p.playable}/{p.questions_total} играбельных
                  {p.compat_pct != null && ` · ${p.compat_pct}%`}
                </div>
              </div>))}
            {discPacks.map(p => (
              <div key={p.id} className="qr-pack"
                onClick={() => { setPackId(p.id); setCollId(0); }}>
                <div className="qr-pack-n">{p.name}</div>
                <div className="ql-muted">
                  {p.source_kind} · {p.playable}/{p.questions_total}
                  {p.relevance ? ` · rel ${p.relevance.toFixed(1)}` : ""}
                  {" · "}{fmtSize(p.size_bytes)}
                </div>
                {p.source_url &&
                  <a href={p.source_url} target="_blank"
                    rel="noreferrer" className="ql-muted"
                    onClick={e => e.stopPropagation()}>src</a>}
              </div>))}
          </div>
        </div>
        <div className="qr-sec">
          <div className="qr-sec-t">Коллекции</div>
          <div className="qr-colls">
            {collections.map(c => (
              <div key={c.id}
                className={`qr-coll ${collId === c.id ? "on" : ""}`}
                onClick={() => { setCollId(c.id); setPackId(0); }}>
                {c.name} <span className="ql-muted">{c.items}</span>
                <span className="qr-del" title="Удалить"
                  onClick={async e => {
                    e.stopPropagation();
                    if (window.confirm(`Удалить коллекцию «${c.name}»?`)) {
                      await quizReviewApi.deleteCollection(c.id);
                      if (collId === c.id) setCollId(0);
                      loadPacks();
                    }
                  }}>×</span>
              </div>))}
            <div className="qr-newcoll">
              <input value={newColl} placeholder="Новая коллекция"
                onChange={e => setNewColl(e.target.value)}
                onKeyDown={e => e.key === "Enter" && mkColl()} />
              <button className="ql-btn" onClick={mkColl}>+</button>
            </div>
          </div>
        </div>
        <div className="qr-sec">
          <div className="qr-sec-t">Таксономия V3</div>
          {taxStats ? (<>
            <div className="ql-muted" style={{ padding: "2px 8px" }}>
              {taxStats.classified}/{taxStats.total} классифицировано
              {" · "}{taxStats.unclassified} без категории
              {" · "}playable {taxStats.playable_classified}/
              {taxStats.playable}
            </div>
            <div className="qr-colls">
              {(taxStats.topics_ranked || []).slice(0, 20).map(t => (
                <div key={t.topic}
                  className={`qr-coll ${taxTopic === t.topic ? "on" : ""}`}
                  onClick={() => openTaxTopic(t.topic)}>
                  {t.label}
                  <span className="ql-muted">
                    {" "}{t.playable_count} playable
                    {t.total_count !== t.playable_count &&
                      ` / ${t.total_count}`}</span>
                </div>))}
              <div className="qr-coll"
                onClick={openTaxQueue}>
                Очередь классификации
                {taxStats.unclassified > 0 &&
                  <span className="ql-muted"> ({taxStats.unclassified})</span>}
              </div>
            </div>
            <div className="qr-filters" style={{ padding: "4px 8px" }}>
              <select value={bulkTopic}
                onChange={e => setBulkTopic(e.target.value)}>
                <option value="">Bulk-топик: —</option>
                {taxTopics.map(t =>
                  <option key={t.slug} value={t.slug}>{t.label}</option>)}
              </select>
              <button className="ql-btn" disabled={!bulkTopic}
                onClick={bulkTaxTopic}>Применить</button>
            </div>
          </>) : <div className="ql-muted" style={{ padding: "2px 8px" }}>
            Нет данных классификации — выполните sync.</div>}
        </div>
        <div className="qr-sec">
          <div className="qr-sec-t">Вид каталога</div>
          <div className="qr-filters">
            <select value={view} onChange={e => setView(e.target.value)}>
              {Object.keys(VIEW_RU).map(v => (
                <option key={v} value={v}>
                  {VIEW_RU[v]}
                  {viewCounts[v] ?
                    ` (${viewCounts[v].questions})` : ""}
                </option>))}
            </select>
          </div>
        </div>
        <div className="qr-sec">
          <div className="qr-sec-t">Фильтры</div>
          <div className="qr-filters">
            <select value={status} onChange={e => setStatus(e.target.value)}>
              <option value="">Статус: все</option>
              {STATUSES.map(s =>
                <option key={s} value={s}>{STATUS_RU[s]}</option>)}
            </select>
            <select value={playable}
              onChange={e => setPlayable(e.target.value)}>
              <option value="">Играбельность: все</option>
              <option value="playable">Только играбельные</option>
              <option value="unsupported">Только отклонённые</option>
              <option value="invalid">Невалидные</option>
            </select>
            <select value={media}
              onChange={e => setMedia(e.target.value)}>
              <option value="">Медиа: все</option>
              <option value="image">Картинки</option>
              <option value="audio">Аудио</option>
              <option value="video">Видео</option>
              <option value="none">Без медиа</option>
            </select>
            <select value={imported}
              onChange={e => setImported(e.target.value)}>
              <option value="">Импорт: все</option>
              <option value="yes">Только импортированные</option>
              <option value="no">Только discovered</option>
            </select>
            <select value={dup}
              onChange={e => setDup(e.target.value)}>
              <option value="">Дубли: все</option>
              <option value="1">Только дубли</option>
              <option value="0">Только уникальные</option>
            </select>
          </div>
        </div>
      </div>
      <div className="qr-center">
        <div className="qr-toolbar">
          <input value={q} placeholder="Поиск по тексту, ответам, пакам…"
            onChange={e => setQ(e.target.value)} />
          <span className="ql-muted">{total} вопросов</span>
          <select value={packId} onChange={e => setPackId(+e.target.value)}>
            <option value={0}>Все паки</option>
            {packs.map(p =>
              <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
          {sel && (
            <select value={collId}
              onChange={e => setCollId(+e.target.value)}>
              <option value={0}>+ в коллекцию…</option>
              {collections.map(c =>
                <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>)}
        </div>
        <div className="qr-actions">
          {STATUSES.map(s => (
            <button key={s} className="ql-btn"
              onClick={() => sel
                ? act([sel.id], s)
                : act([...selIds], s)}
              disabled={!sel && !selIds.size}>
              {STATUS_RU[s]}
            </button>))}
          <button className="ql-btn" disabled={!sel && !selIds.size}
            onClick={addToColl}>+ коллекция</button>
          <span className="ql-muted">выбрано: {selIds.size}</span>
        </div>
        <div className="qr-bulk">
          {(["approved", "rejected"] as const).map(s => (
            <button key={s} className="ql-btn ql-btn--danger"
              onClick={() => bulkFiltered(s)}>
              Bulk: {STATUS_RU[s]} по фильтру</button>))}
        </div>
        {taxTopicData ? (
          <div className="ql-scroll qr-list">
            <div className="qr-sec-t" style={{ padding: "6px 8px" }}>
              Топик: {taxTopicData.label} — {taxTopicData.total} вопросов
              <button className="ql-btn" style={{ marginLeft: 8 }}
                onClick={() => { setTaxTopic(""); setTaxTopicData(null); }}>
                ✕</button>
            </div>
            {taxTopicData.questions.map(it => (
              <div key={it.id}
                className={`qr-row ${sel?.id === it.id ? "on" : ""}`}
                onClick={() => openQ(it.id)}>
                <div className="qr-row-main">
                  <div className="qr-row-t">
                    {it.text_preview || "(без текста)"}</div>
                  <div className="ql-muted">
                    {it.pack_name} · {it.answer_display || "—"}
                  </div>
                </div>
                <div className="qr-row-flags">
                  <TaxonomyBadges tax={it.taxonomy} />
                  <span className={`ql-badge ${it.playable ? "ql-badge--ok" : "ql-badge--err"}`}>
                    {it.playable ? "игра" : "нет"}</span>
                </div>
              </div>))}
          </div>
        ) : taxQueueData ? (
          <div className="ql-scroll qr-list">
            <div className="qr-sec-t" style={{ padding: "6px 8px" }}>
              Очередь классификации — {taxQueueData.total}
              <button className="ql-btn" style={{ marginLeft: 8 }}
                onClick={() => { setTaxQueue(false); setTaxQueueData(null); }}>
                ✕</button>
            </div>
            {taxQueueData.questions.map((it, i) => {
              const row = it as Record<string, unknown>;
              const tax = (row.taxonomy || {}) as QRTaxonomy;
              return (
                <div key={String(row.id ?? i)}
                  className={`qr-row ${sel?.id === Number(row.id) ? "on" : ""}`}
                  onClick={() => Number(row.id) && openQ(Number(row.id))}>
                  <div className="qr-row-main">
                    <div className="qr-row-t">
                      {String(row.text_preview || "(без текста)")}</div>
                    <div className="ql-muted">
                      {String(row.pack_name || "")} ·{" "}
                      {String(row.theme_name || "")}
                    </div>
                  </div>
                  <div className="qr-row-flags">
                    <TaxonomyBadges tax={tax} />
                    {row.playable ?
                      <span className="ql-badge ql-badge--ok">игра</span> :
                      <span className="ql-badge ql-badge--err">нет</span>}
                  </div>
                </div>);
            })}
          </div>
        ) : (
        <div className="ql-scroll qr-list">
          {busy && <div className="ql-muted">Загрузка…</div>}
          {items.map(it => (
            <div key={it.id}
              className={`qr-row ${sel?.id === it.id ? "on" : ""} ${selIds.has(it.id) ? "sel" : ""}`}
              onClick={() => openQ(it.id)}>
              <input type="checkbox" checked={selIds.has(it.id)}
                onClick={e => e.stopPropagation()}
                onChange={e => {
                  const n = new Set(selIds);
                  e.target.checked ? n.add(it.id) : n.delete(it.id);
                  setSelIds(n);
                }} />
              <div className="qr-row-main">
                <div className="qr-row-t">{it.text_preview || "(без текста)"}</div>
                <div className="ql-muted">
                  {it.pack_name} · {it.answer_display || "—"}
                  {it.media_kinds.length > 0 &&
                    ` · ${it.media_kinds.join("/")}`}
                </div>
              </div>
              <div className="qr-row-flags">
                <TaxonomyBadges tax={it.taxonomy} />
                <span className={`ql-badge ${it.playable ? "ql-badge--ok" : "ql-badge--err"}`}>
                  {it.playable ? "игра" : "нет"}</span>
                {it.is_duplicate && <span className="ql-badge">dup</span>}
                <span className="ql-badge">{STATUS_RU[it.review_status]}</span>
              </div>
            </div>))}
          {!items.length && !busy &&
            <div className="ql-muted">Нет вопросов по фильтру</div>}
        </div>
        )}
        <div className="qr-pager">
          <button className="ql-btn" disabled={offset <= 0}
            onClick={() => loadQ(Math.max(0, offset - PAGE))}>←</button>
          <span className="ql-muted">{offset + 1}–{Math.min(offset + PAGE, total)} / {total}</span>
          <button className="ql-btn"
            disabled={offset + PAGE >= total}
            onClick={() => loadQ(offset + PAGE)}>→</button>
        </div>
      </div>
      <div className="qr-right">
        {sel ? <QuestionCard q={sel} topics={taxTopics}
          onCorrect={f => correctTax([sel.id], f)} /> :
          <div className="ql-muted qr-empty">
            Выберите вопрос. J/K — навигация.</div>}
      </div>
    </div>
  );
}
