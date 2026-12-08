import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  quizLibraryApi,
  type QLAcceptanceTest, type QLAssetPublic, type QLCompareResult,
  type QLPack, type QLPackDetail, type QLQuestionDetail,
  type QLQuestionItem, type QLSmartPreview,
} from "../api";

// ---------- helpers ----------

const PAGE = 50;

function Badge({ tone, children }: { tone: string; children: ReactNode }) {
  return <span className={`badge ${tone}`}>{children}</span>;
}

function statusTone(s: string): string {
  if (["approved", "supported", "playable", "stored", "ready",
       "active", "completed"].includes(s)) return "ok";
  if (["partial", "pending", "running", "retry_wait", "imported",
       "question_open", "paused"].includes(s)) return "warn";
  if (["unsupported", "failed", "cancelled", "rejected", "archived",
       "excluded", "blocked", "invalid", "runtime_blocked",
       "missing"].includes(s)) return "err";
  return "muted";
}

function fmtDate(s?: string | null): string {
  if (!s) return "—";
  const d = new Date(s);
  return isNaN(d.getTime()) ? s : d.toLocaleString("ru-RU");
}

function shortDigest(s?: string | null): string {
  return s ? `${s.slice(0, 12)}…` : "—";
}

function reasonLabel(code: string): string {
  const map: Record<string, string> = {
    unsupported_qtype: "неподдерживаемый тип",
    unsupported_answer_kind: "тип ответа не поддерживается",
    answer_kind_not_playable: "вид ответа неиграбелен",
    unsupported_media_kind: "неподдерживаемый медиа-тип",
    unsupported_mechanic: "неподдерживаемая механика",
    invalid_question: "дефект вопроса",
    missing_phase: "нет фазы вопроса",
    empty_phase: "пустая фаза",
    empty_answer: "пустой ответ",
    asset_not_ready: "медиа не готово",
    unsupported_playback: "воспроизведение не поддерживается",
    window_exceeded: "не влезает в окно",
    step_out_of_range: "шаг вне диапазона",
  };
  return map[code] || code;
}

function mediaKindLabel(k: string): string {
  return { image: "изображение", audio: "аудио", video: "видео",
           html: "html", text: "текст" }[k] || k;
}

function coverageLabel(s: string): string {
  return { full: "покрытие полное", partial_budget: "частичное",
           uncoverable: "непокрываемо", budget_overflow: "бюджет превышен" }[s]
    || s || "—";
}

function answerClassLabel(s: string): string {
  return { free_text: "свободный текст", number: "число",
           number_word: "число словами", short_id: "идентификатор",
           version: "версия", date: "дата", multi_element: "составной",
           choice: "выбор" }[s] || s || "—";
}

// ---------- Smart Answers (experimental, shadow-only) ----------

function SmartCard({ smart, packId, qkey, revId }: {
  smart: QLSmartPreview; packId: number; qkey: string;
  revId?: number;
}) {
  const [msg, setMsg] = useState("");
  const [verdict, setVerdict] = useState<QLAcceptanceTest | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const cov = smart.coverage || {} as any;
  const covStatus = String(cov.status || "");

  const test = () => {
    setBusy(true); setErr(""); setVerdict(null);
    quizLibraryApi.acceptanceTest(packId, qkey, msg, revId,
      smart.compiler_fingerprint || undefined)
      .then(setVerdict).catch(e => setErr(String(e)))
      .finally(() => setBusy(false));
  };

  return (
    <div className="card" style={{ borderColor: "var(--warn, #b8860b)" }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h3 style={{ margin: 0 }}>Smart Answers <Badge tone="warn">экспериментально</Badge></h3>
        <Badge tone="muted">shadow-only · не в игре</Badge>
      </div>
      <div className="muted" style={{ fontSize: 12, margin: "6px 0" }}>
        Скомпилированный acceptance-артефакт (preview/1). Показывает,
        что shadow-компилятор <em>принял бы</em> — это НЕ текущее
        поведение скоринга и не гарантирует приём в Discord.
      </div>
      <dl className="kv">
        <dt>Класс ответа</dt>
        <dd>{answerClassLabel(smart.answer_class)}
          {smart.negation_sensitive &&
            <Badge tone="warn"> negation</Badge>}</dd>
        <dt>Matching</dt><dd className="mono" style={{ fontSize: 12 }}>
          {smart.matching_mode} · spec {smart.spec_version}</dd>
        <dt>Fingerprint</dt>
        <dd className="mono" style={{ fontSize: 11 }}
          title={smart.compiler_fingerprint}>
          {smart.compiler_fingerprint?.slice(0, 16)}…</dd>
        <dt>Покрытие AutoMod</dt>
        <dd>
          <Badge tone={covStatus === "full" ? "ok" : "warn"}>
            {coverageLabel(covStatus)}</Badge>{" "}
          <span className="muted" style={{ fontSize: 12 }}>
            regex {cov.regex_count ?? 0}/{cov.regex_budget ?? 10}
            {cov.pattern_lengths?.length
              ? ` · длины: ${cov.pattern_lengths.join(", ")}` : ""}
          </span>
        </dd>
      </dl>

      {!!smart.original_aliases?.length && (
        <div style={{ marginTop: 6 }}>
          <div className="muted" style={{ fontSize: 12 }}>
            Исходные алиасы (L0, из SIQ):</div>
          {smart.original_aliases.map((a, i) => (
            <div key={i} style={{ fontSize: 12 }}>
              {a.text}
              <span className="muted"> · L0/{a.source}
                {a.rule ? ` · ${a.rule}` : ""}</span>
            </div>))}
        </div>)}
      {!!smart.generated_aliases?.length && (
        <div style={{ marginTop: 6 }}>
          <div className="muted" style={{ fontSize: 12 }}>
            Сгенерированные (L2+, не одобрены):</div>
          <div style={{ maxHeight: 140, overflow: "auto" }}>
            {smart.generated_aliases.map((a, i) => (
              <div key={i} style={{ fontSize: 12 }}>
                {a.text}
                <Badge tone="muted"> {a.layer}</Badge>
                <span className="muted"> {a.source}
                  {a.rule ? ` · ${a.rule}` : ""}
                  {a.answer_class ? ` · ${a.answer_class}` : ""}</span>
              </div>))}
          </div>
        </div>)}
      {!!smart.rejected_candidates?.length && (
        <div style={{ marginTop: 6 }}>
          <div className="muted" style={{ fontSize: 12 }}>
            Отклонённые кандидаты ({smart.rejected_candidates.length}):</div>
          <div style={{ maxHeight: 120, overflow: "auto" }}>
            {smart.rejected_candidates.slice(0, 50).map((r, i) => (
              <div key={i} className="mono" style={{ fontSize: 11 }}>
                {r.candidate} <span className="muted">— {r.reason}
                  {r.layer ? ` (${r.layer})` : ""}</span>
              </div>))}
          </div>
        </div>)}
      {!!cov.uncovered?.length && (
        <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>
          Не покрыты AutoMod-бюджетом: {cov.uncovered.join(" · ")}
        </div>)}
      {!!cov.overflow_candidates?.length && (
        <div className="muted" style={{ fontSize: 12 }}>
          Переполнение бюджета: {cov.overflow_candidates.join(" · ")}
        </div>)}
      {!!cov.patterns?.length && (
        <details style={{ marginTop: 6 }}>
          <summary className="muted" style={{ fontSize: 12, cursor: "pointer" }}>
            Скомпилированные regex ({cov.patterns.length}) — только для
            организатора, игрокам не показывать</summary>
          <div style={{ maxHeight: 160, overflow: "auto" }}>
            {cov.patterns.map((p, i) => (
              <div key={i} className="mono" style={{ fontSize: 10,
                wordBreak: "break-all" }}>{p}</div>))}
          </div>
        </details>)}

      <div style={{ marginTop: 10, borderTop: "1px solid var(--line, #333)",
        paddingTop: 8 }}>
        <div className="muted" style={{ fontSize: 12, marginBottom: 4 }}>
          Проверить ответ (shadow-вердикт, не live scoring):</div>
        <div className="row" style={{ gap: 6 }}>
          <input value={msg} onChange={e => setMsg(e.target.value)}
            onKeyDown={e => e.key === "Enter" && test()}
            placeholder="Введите произвольный ответ…"
            style={{ flex: 1, minWidth: 180 }} />
          <button className="btn secondary" style={{ fontSize: 12 }}
            disabled={busy || !msg.trim()} onClick={test}>
            {busy ? "…" : "Проверить"}</button>
        </div>
        {err && <div className="error-box" style={{ marginTop: 6 }}>{err}</div>}
        {verdict && (
          <div style={{ marginTop: 8, fontSize: 12 }}>
            <div>
              Smart (эксперимент):{" "}
              {verdict.smart?.accepted
                ? <Badge tone="ok">принял бы</Badge>
                : <Badge tone="muted">не принял бы</Badge>}
              {verdict.smart?.matched_alias &&
                <span className="muted"> → «{verdict.smart.matched_alias}»
                  {verdict.smart.matched_layer
                    ? ` (${verdict.smart.matched_layer})` : ""}</span>}
              {verdict.smart?.error &&
                <span className="muted"> {verdict.smart.error}</span>}
            </div>
            <div>
              Legacy (текущий движок):{" "}
              {verdict.legacy == null
                ? <span className="muted">н/д</span>
                : verdict.legacy.error
                  ? <span className="muted">{verdict.legacy.error}</span>
                  : verdict.legacy.matched
                    ? <Badge tone="ok">совпадение</Badge>
                    : <Badge tone="muted">нет совпадения</Badge>}
              {verdict.legacy?.matched_answer &&
                <span className="muted"> → «{verdict.legacy.matched_answer}»</span>}
            </div>
            <div className="muted mono" style={{ fontSize: 10, marginTop: 4 }}>
              norm.key={verdict.smart?.normalized_key || "—"}
            </div>
          </div>)}
      </div>
    </div>
  );
}

// ---------- media preview ----------

function MediaPreview({ asset, label }: {
  asset: QLAssetPublic; label?: string;
}) {
  const kind = (asset.kind || "").toLowerCase();
  const url = asset.content_url;
  return (
    <div className="ql-media">
      {kind === "image" && asset.servable !== false && (
        <a href={url} target="_blank" rel="noreferrer">
          <img src={url} alt={asset.key} loading="lazy" />
        </a>
      )}
      {kind === "audio" && asset.servable !== false && (
        <audio controls preload="none" src={url} />
      )}
      {kind === "video" && asset.servable !== false && (
        <video controls preload="metadata" src={url} />
      )}
      {(kind === "html" || asset.servable === false) && (
        <div className="muted" style={{ fontSize: 12 }}>
          тип {mediaKindLabel(kind)} не показывается в превью
          (небезопасный/неподдерживаемый контент)
        </div>
      )}
      <div className="ql-media-meta muted">
        {label && <span>{label} · </span>}
        <span className="mono">{asset.key}</span>
        {" · "}{asset.status}
        {url.includes("variant=source")
          ? " · исходник (source)"
          : url.includes("variant=prepared")
            ? " · prepared (для Discord)"
            : asset.has_prepared
              ? " · prepared (для Discord)"
              : asset.has_source
                ? " · исходник (source) — prepared отсутствует"
                : ""}
        {asset.mime ? ` · ${asset.mime}` : ""}
        {asset.size ? ` · ${Math.round(asset.size / 1024)} KB` : ""}
      </div>
      <div className="row" style={{ fontSize: 11 }}>
        {asset.prepared_url && (
          <a href={asset.prepared_url} target="_blank"
             rel="noreferrer">prepared</a>)}
        {asset.source_url && (
          <a href={asset.source_url} target="_blank"
             rel="noreferrer">source</a>)}
        <a href={url} target="_blank" rel="noreferrer">открыть</a>
      </div>
    </div>
  );
}

// ---------- catalog ----------

function PacksView({ onOpen }: { onOpen: (p: QLPack) => void }) {
  const [packs, setPacks] = useState<QLPack[]>([]);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    setLoading(true);
    quizLibraryApi.packs()
      .then(r => setPacks(r.packs))
      .catch(e => setErr(String(e)))
      .finally(() => setLoading(false));
  }, []);

  if (loading) return <div className="main muted">Загрузка пакетов…</div>;
  if (err) return <div className="error-box">{err}</div>;
  if (!packs.length) {
    return (
      <div className="card muted">
        Пакеты не найдены. Импортируйте SIQ через <code>/quiz import</code>
        в Discord — пакеты появятся здесь.
      </div>
    );
  }
  return (
    <div className="card">
      <table>
        <thead><tr>
          <th>Пакет</th><th>Версия</th><th>Статус</th>
          <th>Вопросы</th><th>V2 ревизии</th><th>Prepare job</th>
          <th>Совместимость</th><th></th>
        </tr></thead>
        <tbody>
          {packs.map(p => {
            const latest = p.revisions[0];
            const adm = p.admission;
            const playable = adm?.counts?.playable ?? 0;
            const totalQ = adm?.questions_total ?? p.total_questions;
            return (
              <tr key={p.id}>
                <td>
                  <strong>{p.name}</strong>
                  <div className="muted" style={{ fontSize: 11 }}>
                    #{p.id} · {p.language || "—"}
                    {p.publisher ? ` · ${p.publisher}` : ""}
                  </div>
                </td>
                <td>{p.version ?? "—"}</td>
                <td><Badge tone={statusTone(p.status)}>{p.status}</Badge></td>
                <td className="mono" style={{ fontSize: 12 }}>
                  {p.active_questions}/{p.total_questions}
                </td>
                <td>
                  {p.revisions.length === 0 && (
                    <span className="muted">нет V2</span>)}
                  {p.revisions.map(r => (
                    <div key={r.id} style={{ fontSize: 12 }}>
                      rev {r.revision}
                      <Badge tone={statusTone(r.compat_status)}>
                        {" "}{r.compat_status}</Badge>
                      {r.pinned_active_sessions > 0 && (
                        <span className="muted"
                          title="Активные сессии на этой ревизии">
                          {" "}📌{r.pinned_active_sessions}</span>)}
                    </div>
                  ))}
                </td>
                <td>
                  {p.prepare_job
                    ? <Badge tone={statusTone(p.prepare_job.status)}>
                        {p.prepare_job.status}
                        {p.prepare_job.attempts > 0 &&
                          ` (${p.prepare_job.attempts})`}</Badge>
                    : <span className="muted">—</span>}
                </td>
                <td style={{ fontSize: 12 }}>
                  {adm ? (
                    <>
                      <Badge tone={statusTone(adm.status || "")}>
                        {adm.status || "—"}</Badge>
                      <div className="muted">
                        playable {playable}/{totalQ}
                      </div>
                      {Object.entries(adm.reason_counts)
                        .slice(0, 3).map(([c, n]) => (
                          <div key={c} className="muted"
                            style={{ fontSize: 11 }}
                            title={reasonLabel(c)}>
                            {reasonLabel(c)}: {n}
                          </div>))}
                    </>
                  ) : latest ? (
                    <span className="muted">rev {latest.revision}: {
                      latest.compat_status}</span>
                  ) : <span className="muted">—</span>}
                </td>
                <td>
                  <button className="btn secondary" style={{ fontSize: 12 }}
                    onClick={() => onOpen(p)}>Открыть</button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

// ---------- pack detail ----------

function PackView({ packId, onQuestions, onBack }: {
  packId: number; onQuestions: () => void; onBack: () => void;
}) {
  const [d, setD] = useState<QLPackDetail | null>(null);
  const [err, setErr] = useState("");
  const [revId, setRevId] = useState<number | undefined>(undefined);
  const [cmpA, setCmpA] = useState("");
  const [cmpB, setCmpB] = useState("");
  const [cmp, setCmp] = useState<QLCompareResult | null>(null);
  const [cmpErr, setCmpErr] = useState("");
  const [cmpBusy, setCmpBusy] = useState(false);

  useEffect(() => {
    setD(null); setErr("");
    quizLibraryApi.pack(packId, revId)
      .then(setD).catch(e => setErr(String(e)));
  }, [packId, revId]);

  if (err) return <div className="error-box">{err}</div>;
  if (!d) return <div className="main muted">Загрузка…</div>;
  const p = d.pack as Record<string, any>;
  const job = d.prepare_job;
  const v2 = d.v2;
  const sel = d.selected_revision;

  return (
    <>
      <div className="topbar">
        <h2 style={{ margin: 0 }}>{p.name as string}
          <span className="muted" style={{ fontSize: 14 }}> #{packId}</span>
        </h2>
        <div className="row">
          <Badge tone={statusTone(String(p.status))}>{String(p.status)}</Badge>
          <button className="btn secondary" style={{ fontSize: 12 }}
            onClick={onQuestions}>Вопросы →</button>
          <button className="btn secondary" style={{ fontSize: 12 }}
            onClick={onBack}>← Пакеты</button>
        </div>
      </div>

      <div className="card">
        <dl className="kv">
          <dt>Версия SIQ</dt><dd>{String(p.version ?? "—")}</dd>
          <dt>Package ID</dt><dd className="mono">{String(p.package_id || "—")}</dd>
          <dt>Язык</dt><dd>{String(p.language || "—")}</dd>
          <dt>Издатель</dt><dd>{String(p.publisher || "—")}</dd>
          <dt>Сложность</dt><dd>{String(p.difficulty ?? "—")}</dd>
          <dt>Ограничение</dt><dd>{String(p.restriction || "—")}</dd>
          <dt>Теги</dt><dd>{(p.tags as string[] || []).join(", ") || "—"}</dd>
          <dt>SHA-256 архива</dt><dd className="mono">{String(p.zip_sha256 || "—")}</dd>
          <dt>Размер архива</dt><dd>{Math.round(Number(p.zip_size || 0) / 1024)} KB</dd>
          <dt>Одобрен</dt><dd>{fmtDate(String(p.approved_at || ""))}</dd>
          <dt>Импортирован</dt><dd>{fmtDate(String(p.created_at || ""))}</dd>
          <dt>Авторы</dt><dd>{JSON.stringify(p.authors || [])}</dd>
          <dt>Источники</dt><dd>{JSON.stringify(p.sources || [])}</dd>
          <dt>Комментарий</dt><dd>{String(p.comments || "—")}</dd>
        </dl>
      </div>

      <div className="card">
        <h3 style={{ marginTop: 0 }}>V2 ревизии</h3>
        {d.revisions.length === 0 && (
          <div className="muted">V2-ревизий нет — prepare job ещё не
            завершён или не запускался. Вопросы доступны в режиме V1.</div>)}
        {d.revisions.length > 0 && (
          <table>
            <thead><tr>
              <th>Rev</th><th>Формат</th><th>Парсер</th><th>Compat</th>
              <th>Уровни</th><th>Причины</th><th>Создана</th>
              <th>Pin</th><th></th>
            </tr></thead>
            <tbody>
              {d.revisions.map(r => (
                <tr key={r.id}
                  style={sel?.id === r.id ? { background: "var(--panel2)" } : {}}>
                  <td className="mono">{r.revision}</td>
                  <td>{r.source_format}</td>
                  <td className="mono" style={{ fontSize: 11 }}>{r.parser_version}</td>
                  <td><Badge tone={statusTone(r.compat_status)}>{r.compat_status}</Badge></td>
                  <td style={{ fontSize: 11 }}>
                    {Object.entries(r.compat_levels).map(([k, v]) => (
                      <div key={k}>{k}: <Badge tone={statusTone(v.status)}>{v.status}</Badge></div>
                    ))}
                  </td>
                  <td style={{ fontSize: 11 }}>
                    {Object.entries(r.compat_reason_codes).slice(0, 4)
                      .map(([c, n]) => (
                        <div key={c} title={reasonLabel(c)}>
                          {reasonLabel(c)}: {n}</div>))}
                  </td>
                  <td className="muted" style={{ fontSize: 12 }}>{fmtDate(r.created_at)}</td>
                  <td className="mono" style={{ fontSize: 11 }}>
                    {r.pinned_sessions > 0
                      ? `${r.pinned_active_sessions}/${r.pinned_sessions}`
                      : "—"}
                  </td>
                  <td>
                    <button className="btn secondary"
                      style={{ fontSize: 11, padding: "3px 8px" }}
                      onClick={() => setRevId(r.id === revId ? undefined : r.id)}>
                      {sel?.id === r.id ? "выбрана" : "выбрать"}</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

          {d.revisions.length > 1 && (
            <div className="card">
              <h3 style={{ marginTop: 0 }}>Сравнение ревизий</h3>
              <div className="row" style={{ gap: 8, flexWrap: "wrap",
                alignItems: "center" }}>
                <select value={cmpA} onChange={e => setCmpA(e.target.value)}>
                  <option value="">ревизия A…</option>
                  {d.revisions.map(r => (
                    <option key={r.id} value={r.id}>
                      rev {r.revision} ({r.compat_status})</option>))}
                </select>
                <span className="muted">→</span>
                <select value={cmpB} onChange={e => setCmpB(e.target.value)}>
                  <option value="">ревизия B…</option>
                  {d.revisions.map(r => (
                    <option key={r.id} value={r.id}>
                      rev {r.revision} ({r.compat_status})</option>))}
                </select>
                <button className="btn secondary" style={{ fontSize: 12 }}
                  disabled={cmpBusy || !cmpA || !cmpB || cmpA === cmpB}
                  onClick={() => {
                    setCmpBusy(true); setCmpErr(""); setCmp(null);
                    quizLibraryApi.compareRevisions(
                      packId, Number(cmpA), Number(cmpB))
                      .then(setCmp).catch(e => setCmpErr(String(e)))
                      .finally(() => setCmpBusy(false));
                  }}>Сравнить</button>
              </div>
              {cmpErr && <div className="error-box"
                style={{ marginTop: 6 }}>{cmpErr}</div>}
              {cmp && (
                <div style={{ marginTop: 10, fontSize: 12 }}>
                  <div className="row" style={{ gap: 10, flexWrap: "wrap" }}>
                    <span>rev {cmp.from.revision} → rev {cmp.to.revision}</span>
                    <Badge tone="ok">без изменений: {cmp.summary.unchanged}</Badge>
                    <Badge tone="warn">изменено: {cmp.summary.changed}</Badge>
                    <Badge tone="muted">только в A: {cmp.summary.only_in_from}</Badge>
                    <Badge tone="muted">только в B: {cmp.summary.only_in_to}</Badge>
                  </div>
                  {!!cmp.changed.length && (
                    <table style={{ marginTop: 8 }}>
                      <thead><tr><th>#</th><th>Вопрос</th>
                        <th>Изменённые поля</th></tr></thead>
                      <tbody>
                        {cmp.changed.slice(0, 100).map(c => (
                          <tr key={c.question_key}>
                            <td className="mono" style={{ fontSize: 11 }}>
                              {c.ordinal}</td>
                            <td style={{ fontSize: 12,
                              maxWidth: 320 }}>{c.text_preview}</td>
                            <td className="mono" style={{ fontSize: 11 }}>
                              {c.fields.join(", ")}</td>
                          </tr>))}
                      </tbody>
                    </table>)}
                  {cmp.changed_truncated &&
                    <div className="muted">… показаны первые 500</div>}
                </div>)}
            </div>
          )}

      <div className="grid">
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Prepare job</h3>
          {job ? (
            <dl className="kv">
              <dt>Статус</dt><dd><Badge tone={statusTone(job.status)}>{job.status}</Badge></dd>
              <dt>Попытки</dt><dd>{job.attempts}/{job.max_attempts}</dd>
              <dt>Ревизия</dt><dd className="mono">{job.revision_id ?? "—"}</dd>
              <dt>Обновлён</dt><dd>{fmtDate(job.updated_at)}</dd>
              <dt>Ошибка</dt><dd className="muted">{job.last_error || "—"}</dd>
              {job.result && Object.keys(job.result).length > 0 && (
                <><dt>Результат</dt>
                <dd><pre className="mono" style={{ fontSize: 11,
                  whiteSpace: "pre-wrap", maxHeight: 200,
                  overflow: "auto" }}>{JSON.stringify(job.result, null, 1).slice(0, 3000)}</pre></dd></>
              )}
            </dl>
          ) : <div className="muted">Задач подготовки не было</div>}
        </div>

        <div className="card">
          <h3 style={{ marginTop: 0 }}>Вопросы V1 (quiz_questions)</h3>
          <div className="muted" style={{ fontSize: 12 }}>
            всего {d.v1_questions.total} · по статусам:{" "}
            {Object.entries(d.v1_questions.by_status)
              .map(([k, v]) => `${k}: ${v}`).join(" · ") || "—"}
          </div>
          <div style={{ marginTop: 8, fontSize: 12 }}>
            {d.v1_questions.themes.slice(0, 12).map(t => (
              <span key={t.name} className="badge muted"
                style={{ marginRight: 4, marginBottom: 4 }}>
                {t.name}: {t.questions}</span>
            ))}
          </div>
        </div>
      </div>

      {v2 && (
        <>
          <div className="card">
            <h3 style={{ marginTop: 0 }}>
              Ревизия {sel ? `#${sel.revision}` : ""} — вопросы и медиа
            </h3>
            {sel && (
              <div className="muted" style={{ fontSize: 12, marginBottom: 8 }}>
                выбранная ревизия: id {sel.id} · compat{" "}
                <Badge tone={statusTone(sel.compat_status)}>{sel.compat_status}</Badge>
                {" · "}digest {shortDigest(sel.source_digest)}
                {sel.pinned_sessions > 0 &&
                  ` · запинена сессиями: ${sel.pinned_active_sessions} активных / ${sel.pinned_sessions} всего`}
                {" · "}это НЕ гарантия Discord-playability — см. admission ниже.
              </div>
            )}
            <dl className="kv">
              <dt>Admission</dt>
              <dd>
                {v2.admission.status &&
                  <Badge tone={statusTone(v2.admission.status)}>
                    {v2.admission.status}</Badge>}
                {" "}playable {v2.admission.counts?.playable ?? 0}/
                {v2.admission.questions_total ?? v2.questions_total}
              </dd>
              <dt>По статусам</dt>
              <dd>{Object.entries(v2.admission.counts || {})
                .map(([k, v]) => `${k}: ${v}`).join(" · ") || "—"}</dd>
              <dt>Причины исключения</dt>
              <dd>{Object.entries(v2.admission.reason_counts || {})
                .sort((a, b) => b[1] - a[1]).slice(0, 12)
                .map(([c, n]) =>
                  <div key={c} style={{ fontSize: 12 }}>
                    {reasonLabel(c)} <span className="mono">({c})</span>: {n}
                  </div>)}
              </dd>
              <dt>Медиа</dt>
              <dd>
                вопросов с медиа: {v2.media.questions_with_media} ·
                элементов: {v2.media.media_items_total} ·{" "}
                {Object.entries(v2.media.media_kind_questions)
                  .map(([k, v]) => `${mediaKindLabel(k)}: ${v}`).join(" · ")}
              </dd>
            </dl>
          </div>

          <div className="card">
            <h3 style={{ marginTop: 0 }}>Раунды и темы</h3>
            <table>
              <thead><tr><th>Раунд</th><th>Вопросов</th><th>Темы</th></tr></thead>
              <tbody>
                {v2.rounds_themes.rounds.map(r => (
                  <tr key={r.name}>
                    <td>{r.name}</td><td>{r.questions}</td>
                    <td style={{ fontSize: 12 }}>
                      {r.themes.slice(0, 8).map(t =>
                        `${t.name} (${t.questions})`).join(", ")}
                      {r.themes.length > 8 && " …"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </>
  );
}

// ---------- questions list ----------

function QuestionsView({ packId, detail, onBack, onQuestion }: {
  packId: number;
  detail: QLPackDetail | null;
  onBack: () => void;
  onQuestion: (engine: string, key: string | number,
              revisionId: number | undefined,
              siblings?: { engine: string; key: string | number;
                rev?: number }[]) => void;
}) {
  const [items, setItems] = useState<QLQuestionItem[]>([]);
  const [total, setTotal] = useState(0);
  const [engine, setEngine] = useState<string>("");
  const [revId, setRevId] = useState<number | undefined>(undefined);
  const [q, setQ] = useState("");
  const [qApplied, setQApplied] = useState("");
  const [theme, setTheme] = useState("");
  const [round, setRound] = useState("");
  const [media, setMedia] = useState("");
  const [playability, setPlayability] = useState("");
  const [status, setStatus] = useState("");
  const [answerClass, setAnswerClass] = useState("");
  const [smartCov, setSmartCov] = useState("");
  const [exclReason, setExclReason] = useState("");
  const [exclApplied, setExclApplied] = useState("");
  const [offset, setOffset] = useState(0);
  const [err, setErr] = useState("");

  const themes = detail?.v2?.rounds_themes.rounds.flatMap(r =>
    r.themes.map(t => t.name)) ?? [];
  const rounds = detail?.v2?.rounds_themes.rounds.map(r => r.name) ?? [];

  useEffect(() => { setOffset(0); }, [qApplied, theme, round, media,
    playability, status, answerClass, smartCov, exclApplied, revId,
    engine]);

  useEffect(() => {
    setErr("");
    quizLibraryApi.questions(packId, {
      engine: engine || undefined, revision_id: revId,
      q: qApplied, theme, round: round, media, playability, status,
      answer_class: answerClass || undefined,
      smart: smartCov || undefined,
      exclude_reason: exclApplied || undefined,
      limit: PAGE, offset,
    }).then(r => {
      setItems(r.items); setTotal(r.total); setEngine(r.engine);
    }).catch(e => setErr(String(e)));
  }, [packId, revId, qApplied, theme, round, media, playability,
      status, answerClass, smartCov, exclApplied, offset]);

  const siblings = items.map(it => ({
    engine, key: it.question_key ?? it.id ?? 0, rev: revId }));

  const selRev = detail?.selected_revision;
  return (
    <>
      <div className="topbar">
        <h2 style={{ margin: 0 }}>Вопросы пакета #{packId}
          {engine === "v2" && selRev &&
            <span className="muted" style={{ fontSize: 13 }}>
              {" "}· V2 rev {selRev.revision} ({selRev.compat_status})</span>}
          {engine === "v1" &&
            <span className="muted" style={{ fontSize: 13 }}> · V1</span>}
        </h2>
        <button className="btn secondary" style={{ fontSize: 12 }}
          onClick={onBack}>← Пакет</button>
      </div>
      {err && <div className="error-box">{err}</div>}

      <div className="card">
        <div className="row" style={{ gap: 8, flexWrap: "wrap",
          alignItems: "center" }}>
          <input placeholder="Поиск по тексту/теме/раунду…" value={q}
            onChange={e => setQ(e.target.value)}
            onKeyDown={e => e.key === "Enter" && setQApplied(q)}
            style={{ width: 240 }} />
          <button className="btn secondary" style={{ fontSize: 12 }}
            onClick={() => setQApplied(q)}>Найти</button>
          <select value={theme} onChange={e => setTheme(e.target.value)}>
            <option value="">все темы</option>
            {themes.map(t => <option key={t} value={t}>{t}</option>)}
          </select>
          <select value={round} onChange={e => setRound(e.target.value)}>
            <option value="">все раунды</option>
            {rounds.map(r => <option key={r} value={r}>{r}</option>)}
          </select>
          <select value={media} onChange={e => setMedia(e.target.value)}>
            <option value="">медиа: все</option>
            <option value="with">с медиа</option>
            <option value="without">без медиа</option>
            <option value="image">image</option>
            <option value="audio">audio</option>
            <option value="video">video</option>
            <option value="html">html</option>
          </select>
          {engine === "v2" && (
            <select value={playability}
              onChange={e => setPlayability(e.target.value)}>
              <option value="">playability: все</option>
              <option value="playable">playable</option>
              <option value="supported">supported</option>
              <option value="pending">pending</option>
              <option value="unsupported">unsupported</option>
              <option value="invalid">invalid</option>
              <option value="runtime_blocked">runtime_blocked</option>
              <option value="excluded">excluded (importer)</option>
            </select>)}
          <input placeholder="Причина исключения…" value={exclReason}
            onChange={e => setExclReason(e.target.value)}
            onKeyDown={e => e.key === "Enter" && setExclApplied(exclReason)}
            style={{ width: 150 }} />
          {engine === "v2" && (
            <>
              <select value={answerClass}
                onChange={e => setAnswerClass(e.target.value)}
                title="Smart Answers: класс ответа">
                <option value="">класс: все</option>
                <option value="free_text">free_text</option>
                <option value="number">number</option>
                <option value="number_word">number_word</option>
                <option value="short_id">short_id</option>
                <option value="version">version</option>
                <option value="date">date</option>
                <option value="multi_element">multi_element</option>
                <option value="choice">choice</option>
                <option value="none">без smart-артефакта</option>
              </select>
              <select value={smartCov}
                onChange={e => setSmartCov(e.target.value)}
                title="Smart Answers: покрытие AutoMod">
                <option value="">smart: все</option>
                <option value="full">покрытие: full</option>
                <option value="partial_budget">partial_budget</option>
                <option value="uncoverable">uncoverable</option>
                <option value="budget_overflow">budget_overflow</option>
                <option value="none">нет артефакта</option>
              </select>
            </>)}
          <select value={status} onChange={e => setStatus(e.target.value)}>
            <option value="">status: все</option>
            <option value="active">active</option>
            <option value="excluded">excluded</option>
            <option value="unsupported">unsupported</option>
            <option value="archived">archived</option>
          </select>
          {detail && detail.revisions.length > 1 && (
            <select value={revId ?? ""}
              onChange={e => setRevId(e.target.value ? Number(e.target.value) : undefined)}>
              <option value="">rev: последняя</option>
              {detail.revisions.map(r => (
                <option key={r.id} value={r.id}>rev {r.revision} ({r.compat_status})</option>
              ))}
            </select>)}
          <span className="muted">{total} вопросов</span>
        </div>
      </div>

      <div className="card">
        <table>
          <thead><tr>
            <th>#</th><th>Текст</th><th>Тема / раунд</th>
            <th>Тип</th><th>Медиа</th><th>Ответ</th>
            <th>Playability</th><th>Статус</th>
          </tr></thead>
          <tbody>
            {items.map((it, i) => (
              <tr key={it.question_key ?? it.id ?? i}
                style={{ cursor: "pointer" }}
                onClick={() => onQuestion(
                  engine, it.question_key ?? it.id ?? 0, revId,
                  siblings)}>
                <td className="mono" style={{ fontSize: 11 }}>
                  {it.ordinal}</td>
                <td style={{ maxWidth: 380 }}>
                  {it.text_preview || <span className="muted">(без текста)</span>}
                  {it.exclude_reason &&
                    <div className="muted" style={{ fontSize: 11 }}>
                      {it.exclude_reason}</div>}
                </td>
                <td style={{ fontSize: 12 }}>
                  {it.theme_name || "—"}
                  <div className="muted">{it.round_name}</div></td>
                <td style={{ fontSize: 12 }}>{it.question_type || "—"}</td>
                <td style={{ fontSize: 11 }}>
                  {it.has_media
                    ? it.media_kinds.map(k =>
                        <Badge key={k} tone="muted">{k}</Badge>)
                    : <span className="muted">—</span>}
                </td>
                <td style={{ fontSize: 11 }} className="muted">
                  {engine === "v1"
                    ? `${it.answer_count ?? 0} ответов`
                    : it.answer_kind || "—"}
                  {it.smart && (
                    <div>
                      <Badge tone={it.smart.coverage_status === "full"
                        ? "ok" : "warn"}>
                        {it.smart.coverage_status || "smart"}</Badge>
                      <span className="muted" style={{ fontSize: 10 }}>
                        {" "}{answerClassLabel(it.smart.answer_class)}
                      </span>
                    </div>)}
                </td>
                <td style={{ fontSize: 11 }}>
                  {it.admission && (
                    <Badge tone={statusTone(it.admission.status)}>
                      {it.admission.status}
                      {it.admission.primary_reason
                        ? ` · ${it.admission.primary_reason}` : ""}
                    </Badge>)}
                </td>
                <td><Badge tone={statusTone(it.status)}>{it.status}</Badge></td>
              </tr>
            ))}
            {!items.length && !err && (
              <tr><td colSpan={8} className="muted">
                Ничего не найдено</td></tr>)}
          </tbody>
        </table>
        <div className="row" style={{ marginTop: 8 }}>
          <button className="btn secondary" style={{ fontSize: 12 }}
            disabled={offset <= 0}
            onClick={() => setOffset(Math.max(0, offset - PAGE))}>
            ← Назад</button>
          <span className="muted">
            {total ? `${offset + 1}–${Math.min(offset + PAGE, total)} / ${total}` : "0"}
          </span>
          <button className="btn secondary" style={{ fontSize: 12 }}
            disabled={offset + PAGE >= total}
            onClick={() => setOffset(offset + PAGE)}>
            Вперёд →</button>
        </div>
      </div>
    </>
  );
}

// ---------- question detail ----------

function QuestionView({ packId, engine, key_, revisionId, onBack,
                        onPrev, onNext }: {
  packId: number; engine: string; key_: string | number;
  revisionId?: number; onBack: () => void;
  onPrev?: () => void; onNext?: () => void;
}) {
  const [d, setD] = useState<QLQuestionDetail | null>(null);
  const [err, setErr] = useState("");
  const [variant, setVariant] = useState<"auto" | "prepared" | "source">("auto");

  useEffect(() => {
    setD(null); setErr("");
    const p = engine === "v1"
      ? quizLibraryApi.questionV1(packId, Number(key_))
      : quizLibraryApi.questionV2(packId, String(key_), revisionId);
    p.then(setD).catch(e => setErr(String(e)));
  }, [packId, engine, key_, revisionId]);

  if (err) return <div className="error-box">{err}</div>;
  if (!d) return <div className="main muted">Загрузка…</div>;
  const q = d.question;
  const media = d.media || {};
  const rev = d.revision;

  const mediaList = (phase: string, items?: { kind: string;
    asset_key: string | null; value: string;
    parallel_group?: string | null; seq?: boolean;
    au_cover?: boolean }[] | null) =>
    (items || []).map((m, i) => {
      const a = m.asset_key ? media[m.asset_key] : undefined;
      if (!a || (a as any).missing_manifest) {
        return (
          <div key={i} className="ql-media">
            <div className="muted" style={{ fontSize: 12 }}>
              {mediaKindLabel(m.kind)}: {m.value || m.asset_key}
              {m.asset_key && " — нет в manifest"}
            </div>
          </div>);
      }
      const asset = a as QLAssetPublic;
      return <MediaPreview key={i} asset={asset}
        label={`${phase} · ${i + 1}` +
          (m.seq ? " · seq" : m.au_cover ? " · au→mp4" : "")} />;
    });

  return (
    <>
      <div className="topbar">
        <h2 style={{ margin: 0 }}>Вопрос {engine === "v2"
          ? q.question_key : `#${q.id}`}</h2>
        <div className="row">
          {onPrev && (
            <button className="btn secondary" style={{ fontSize: 12 }}
              onClick={onPrev}>← пред.</button>)}
          {onNext && (
            <button className="btn secondary" style={{ fontSize: 12 }}
              onClick={onNext}>след. →</button>)}
          <button className="btn secondary" style={{ fontSize: 12 }}
            onClick={onBack}>← К списку</button>
        </div>
      </div>

      {rev && (
        <div className="notice" style={{ fontSize: 12 }}>
          Ревизия: <strong>#{rev.revision}</strong> (id {rev.id}) ·{" "}
          <Badge tone={statusTone(rev.compat_status)}>{rev.compat_status}</Badge>{" "}
          · {rev.source_format} · parser {rev.parser_version} ·{" "}
          digest {shortDigest(rev.source_digest)} · создана {fmtDate(rev.created_at)}
          {rev.pinned_sessions > 0 &&
            ` · запинена: ${rev.pinned_active_sessions} активных сессий`}
          {" — "}техническая ревизия ≠ подтверждённая Discord-playability.
        </div>
      )}

      <div className="card">
        <h3 style={{ marginTop: 0 }}>Текст вопроса</h3>
        <div style={{ whiteSpace: "pre-wrap" }}>
          {q.text || <span className="muted">(пусто — только медиа)</span>}
        </div>
        <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>
          раунд: {String(q.round_name || "—")} · тема:{" "}
          {String(q.theme_name || "—")} · тип:{" "}
          {String(q.question_type || "—")} · №{String(q.ordinal)}
          {q.cost != null && ` · cost ${q.cost}`}
        </div>
      </div>

      {(q.question_media as any[])?.length ? (
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Медиа вопроса (порядок показа)</h3>
          <div className="ql-media-strip">
            {mediaList("вопрос", q.question_media as any)}
          </div>
        </div>
      ) : null}

      <div className="grid">
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Ответ (канонический)</h3>
          {q.answer ? (
            <dl className="kv">
              <dt>Вид</dt><dd>{q.answer.kind}</dd>
              <dt>Канонический</dt>
              <dd><strong>{q.answer.display || "—"}</strong></dd>
              {!!q.answer.aliases?.length && (<>
                <dt>Aliases ({q.answer.aliases.length})</dt>
                <dd>{q.answer.aliases.join(" · ")}</dd></>)}
              {!!q.answer.composite?.length && (<>
                <dt>Composite</dt>
                <dd>{q.answer.composite.join(" + ")}</dd></>)}
              {!!q.answer.choices?.length && (<>
                <dt>Варианты</dt>
                <dd>{q.answer.choices.map(c =>
                  <div key={c.id || c.text}>
                    {c.correct ? "✅ " : "▫️ "}{c.text}
                    {c.asset_key &&
                      <span className="muted"> [media]</span>}
                  </div>)}</dd></>)}
              {q.answer.numeric && (<>
                <dt>Numeric</dt>
                <dd className="mono" style={{ fontSize: 12 }}>
                  {JSON.stringify(q.answer.numeric)}</dd></>)}
              <dt>Регистр</dt>
              <dd>{q.answer.case_sensitive ? "учитывается" : "игнорируется"}</dd>
            </dl>
          ) : engine === "v1" ? (
            <dl className="kv">
              <dt>Правильные</dt>
              <dd>{(q.right_answers as string[] || []).join(" · ") || "—"}</dd>
              <dt>Неверные</dt>
              <dd className="muted">
                {(q.wrong_answers as string[] || []).slice(0, 20).join(" · ")}
                {(q.wrong_answers as string[] || []).length > 20 && " …"}
              </dd>
            </dl>
          ) : <div className="muted">нет данных</div>}
          {(q.answer_media as any[])?.length ? (
            <div className="ql-media-strip" style={{ marginTop: 10 }}>
              {mediaList("ответ", q.answer_media as any)}
            </div>) : null}
          {q.answer_phase_text ? (
            <div style={{ marginTop: 8, fontSize: 12 }}>
              <span className="muted">Текст фазы ответа: </span>
              {String(q.answer_phase_text)}
            </div>) : null}
        </div>

        <div className="card">
          <h3 style={{ marginTop: 0 }}>Пояснение и метаданные</h3>
          <dl className="kv">
            <dt>Пояснение</dt>
            <dd style={{ whiteSpace: "pre-wrap" }}>
              {String(q.explanation_text || "—")}</dd>
            <dt>Комментарий</dt>
            <dd style={{ whiteSpace: "pre-wrap" }}>
              {String(q.comments || "—")}</dd>
            <dt>Showman</dt>
            <dd style={{ whiteSpace: "pre-wrap" }}>
              {String(q.showman_comments || "—")}</dd>
            <dt>Авторы</dt>
            <dd className="mono" style={{ fontSize: 11 }}>
              {JSON.stringify(q.authors || q.sources || "—")}</dd>
            <dt>Источники</dt>
            <dd className="mono" style={{ fontSize: 11 }}>
              {JSON.stringify(q.sources || "—")}</dd>
          </dl>
        </div>
      </div>

      {engine === "v2" && q.question_key && (
        <>
          {d.smart ? (
            <SmartCard smart={d.smart} packId={packId}
              qkey={String(q.question_key)} revId={revisionId} />
          ) : (
            <div className="card muted" style={{ fontSize: 12 }}>
              Smart Answers: артефакт для этого вопроса не найден
              (shadow compile не производился для этой ревизии или
              вопрос исключён из компиляции). <Badge tone="muted">
              экспериментально</Badge>
            </div>
          )}
        </>
      )}

      <div className="card">
        <h3 style={{ marginTop: 0 }}>Статус и совместимость</h3>
        <div className="row" style={{ gap: 8 }}>
          <Badge tone={statusTone(String(q.status))}>{String(q.status)}</Badge>
          {q.exclude_reason != null && (
            <Badge tone="err">exclude: {String(q.exclude_reason)}</Badge>)}
          {q.enabled === false && <Badge tone="warn">disabled</Badge>}
          {q.shown_count != null &&
            <span className="muted">shown: {String(q.shown_count)}</span>}
        </div>
        {q.admission && (
          <dl className="kv" style={{ marginTop: 10 }}>
            <dt>Admission</dt>
            <dd>
              <Badge tone={statusTone(q.admission.status)}>
                {q.admission.status}</Badge>
              {q.admission.playable &&
                <Badge tone="ok"> playable</Badge>}
              {q.admission.primary_reason &&
                <span className="muted">
                  {" "}{reasonLabel(q.admission.primary_reason)}
                  {" "}({q.admission.primary_reason})
                  {q.admission.primary_stage
                    ? ` · ${q.admission.primary_stage}` : ""}
                </span>}
            </dd>
            <dt>Уровни</dt>
            <dd className="mono" style={{ fontSize: 12 }}>
              structural_ok={String((q.admission as any).structural_ok)} ·{" "}
              technical_ok={String((q.admission as any).technical_ok)} ·{" "}
              runtime_ok={String((q.admission as any).runtime_ok)}
              {q.admission.technical_reason &&
                ` · tech: ${q.admission.technical_reason}`}
              {q.admission.runtime_reason &&
                ` · runtime: ${q.admission.runtime_reason}`}
            </dd>
            <dt>Answer kind</dt><dd>{q.admission.answer_kind || "—"}</dd>
            <dt>UX class</dt><dd>{q.admission.ux_class || "—"}</dd>
          </dl>
        )}
        {!!(q.diagnostics as string[] | undefined)?.length && (
          <div style={{ marginTop: 8 }}>
            <div className="muted" style={{ fontSize: 12 }}>diagnostics:</div>
            {(q.diagnostics as string[]).map((d, i) => (
              <div key={i} className="mono" style={{ fontSize: 11 }}>{d}</div>))}
          </div>)}
      </div>

      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <h3 style={{ margin: 0 }}>Все медиа-ассеты вопроса</h3>
          <div className="row" style={{ gap: 6, fontSize: 12 }}>
            <span className="muted">вариант:</span>
            {(["auto", "prepared", "source"] as const).map(v => (
              <button key={v}
                className={`btn ${variant === v ? "" : "secondary"}`}
                style={{ fontSize: 11, padding: "3px 8px" }}
                onClick={() => setVariant(v)}>{v}</button>
            ))}
          </div>
        </div>
        <div className="ql-media-strip" style={{ marginTop: 10 }}>
          {Object.values(media).map(a => {
            const asset = a as QLAssetPublic;
            if ((a as any).missing_manifest) {
              return <div key={asset.key} className="ql-media muted"
                style={{ fontSize: 12 }}>{asset.key} — нет в manifest</div>;
            }
            const url = variant === "prepared" && asset.prepared_url
              ? asset.prepared_url
              : variant === "source" && asset.source_url
                ? asset.source_url : asset.content_url;
            return <MediaPreview key={asset.key}
              asset={{ ...asset, content_url: url }} />;
          })}
          {!Object.keys(media).length && (
            <span className="muted">медиа-ассетов нет</span>)}
        </div>
        <div className="muted" style={{ fontSize: 11, marginTop: 8 }}>
          source — оригинал из .siq (quiz_time_v2_media/pack_N);
          prepared — производный файл AssetStore (quiz_time_v2/prepared).
          Оба отдаются только через этот API (no-store, nosniff).
        </div>
      </div>

      {!!(d.composed as any[] | undefined)?.length && (
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Скомпонованные ассеты (prepared)</h3>
          <div className="muted" style={{ fontSize: 12, marginBottom: 8 }}>
            Синтетические MP4/медиа, собранные prepare-pipeline
            (policy v{String((d.composed as any[])[0]?.policy ?? "?")})
            из member-ассетов этого вопроса — то, что реально
            увидит Discord-клиент. Привязка по question_key + фазе.
          </div>
          <div className="ql-media-strip">
            {(d.composed as any[]).map(c => (
              <div key={c.key} className="ql-media">
                {c.content_url && c.kind === "video" && (
                  <video controls preload="metadata"
                    src={c.content_url} style={{ maxWidth: 360 }} />)}
                {c.content_url && c.kind === "image" && (
                  <img src={c.content_url} alt={c.key}
                    style={{ maxWidth: 360 }} loading="lazy" />)}
                {c.content_url && c.kind === "audio" && (
                  <audio controls preload="none" src={c.content_url} />)}
                {!c.content_url && (
                  <div className="muted" style={{ fontSize: 12 }}>
                    {c.key} — файл недоступен</div>)}
                <div className="ql-media-meta muted">
                  <span className="mono">{c.key}</span>
                  {" · "}{c.phase} · {c.group}
                  {c.mime ? ` · ${c.mime}` : ""}
                  {c.size ? ` · ${Math.round(c.size / 1024)} KB` : ""}
                </div>
                <div className="muted" style={{ fontSize: 11 }}>
                  members: {(c.member_keys || []).join(", ") || "—"}
                  {c.duration_ms
                    ? ` · ${Math.round(c.duration_ms / 1000)}s` : ""}
                </div>
                {c.content_url && (
                  <div className="row" style={{ fontSize: 11 }}>
                    <a href={c.content_url} target="_blank"
                      rel="noreferrer">открыть</a>
                  </div>)}
              </div>
            ))}
          </div>
        </div>
      )}
    </>
  );
}

// ---------- root ----------

// Deep links: #quiz-library[/pack/{id}[/questions|/question/{engine}/{key}?rev={id}]]
type QLState = {
  view: "packs" | "pack" | "questions" | "question";
  packId: number;
  qEngine: string; qKey: string | number; qRev?: number;
};

function parseQLHash(): QLState | null {
  const raw = window.location.hash.replace(/^#\/?/, "");
  if (!raw.startsWith("quiz-library")) return null;
  const [path, qs] = raw.split("?");
  const parts = path.split("/");
  if (parts[0] !== "quiz-library") return null;
  const base: QLState = { view: "packs", packId: 0,
    qEngine: "v2", qKey: "", qRev: undefined };
  if (parts[1] !== "pack" || !parts[2]) return base;
  const pid = Number(parts[2]);
  if (!pid) return base;
  base.packId = pid;
  if (parts[3] === "questions") { base.view = "questions"; return base; }
  if (parts[3] === "question" && parts[5] != null) {
    base.view = "question";
    base.qEngine = parts[4] === "v1" ? "v1" : "v2";
    try { base.qKey = decodeURIComponent(parts[5]); }
    catch { base.qKey = parts[5]; }
    const rev = new URLSearchParams(qs || "").get("rev");
    base.qRev = rev ? Number(rev) : undefined;
    return base;
  }
  base.view = "pack";
  return base;
}

function qlHash(s: QLState): string {
  if (s.view === "packs") return "quiz-library";
  const p = `quiz-library/pack/${s.packId}`;
  if (s.view === "pack") return p;
  if (s.view === "questions") return `${p}/questions`;
  const key = encodeURIComponent(String(s.qKey));
  return `${p}/question/${s.qEngine}/${key}` +
    (s.qRev ? `?rev=${s.qRev}` : "");
}

export default function QuizLibrary() {
  const [init] = useState(parseQLHash);
  const [view, setView] = useState<QLState["view"]>(
    init?.view ?? "packs");
  const [packId, setPackId] = useState(init?.packId ?? 0);
  const [detail, setDetail] = useState<QLPackDetail | null>(null);
  const [qEngine, setQEngine] = useState(init?.qEngine ?? "v2");
  const [qKey, setQKey] = useState<string | number>(init?.qKey ?? "");
  const [qRev, setQRev] = useState<number | undefined>(init?.qRev);
  const [siblings, setSiblings] = useState<
    { engine: string; key: string | number; rev?: number }[]>([]);
  const lastHash = useRef<string | null>(null);

  const cur: QLState = { view, packId, qEngine, qKey, qRev };

  // state -> hash (пишем только при реальном изменении)
  useEffect(() => {
    const h = "#" + qlHash(cur);
    if (window.location.hash !== h) {
      lastHash.current = h;
      window.location.hash = h;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [view, packId, qEngine, qKey, qRev]);

  // hash -> state (внешние переходы / back-forward)
  useEffect(() => {
    const onHash = () => {
      const h = "#" + window.location.hash.slice(1);
      if (h === lastHash.current) return;
      lastHash.current = h;
      const s = parseQLHash();
      if (!s) return;
      setView(s.view); setPackId(s.packId);
      setQEngine(s.qEngine); setQKey(s.qKey); setQRev(s.qRev);
      if (s.view === "questions" && s.packId) {
        quizLibraryApi.pack(s.packId).then(setDetail)
          .catch(() => {});
      }
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  // deep-link mount: questions view нужен pack detail для фильтров
  useEffect(() => {
    if (init?.view === "questions" && init.packId) {
      quizLibraryApi.pack(init.packId).then(setDetail).catch(() => {});
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const openPack = (p: QLPack) => {
    setPackId(p.id); setDetail(null); setView("pack");
  };
  const openQuestions = () => {
    quizLibraryApi.pack(packId).then(setDetail).catch(() => {});
    setView("questions");
  };
  const openQuestion = (engine: string, key: string | number,
                         revisionId?: number,
                         sib?: { engine: string; key: string | number;
                           rev?: number }[]) => {
    setQEngine(engine === "v1" ? "v1" : "v2");
    setQKey(key); setQRev(revisionId); setView("question");
    if (sib) setSiblings(sib);
  };

  // prev/next внутри текущей выборки списка вопросов
  const sibIndex = siblings.findIndex(s =>
    s.engine === qEngine && String(s.key) === String(qKey));
  const goSibling = (dir: -1 | 1) => {
    const n = siblings[sibIndex + dir];
    if (!n) return;
    setQEngine(n.engine === "v1" ? "v1" : "v2");
    setQKey(n.key); setQRev(n.rev);
  };

  if (view === "packs") {
    return (
      <>
        <div className="topbar">
          <h2 style={{ margin: 0 }}>Quiz Library — пакеты SIQ</h2>
        </div>
        <PacksView onOpen={openPack} />
      </>
    );
  }
  if (view === "pack") {
    return (
      <PackView packId={packId} onQuestions={openQuestions}
        onBack={() => setView("packs")} />
    );
  }
  if (view === "questions") {
    return (
      <QuestionsView packId={packId} detail={detail}
        onBack={() => setView("pack")}
        onQuestion={openQuestion} />
    );
  }
  return (
    <QuestionView packId={packId} engine={qEngine} key_={qKey}
      revisionId={qRev}
      onBack={() => setView("questions")}
      onPrev={sibIndex > 0 ? () => goSibling(-1) : undefined}
      onNext={sibIndex >= 0 && sibIndex < siblings.length - 1
        ? () => goSibling(1) : undefined} />
  );
}
