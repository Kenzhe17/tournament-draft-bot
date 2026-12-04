export default function StatusPage({ title, description, health }: {
  title: string; description: string; health?: string;
}) {
  return (
    <>
      <div className="cc-page-header"><h1 className="cc-h1">{title}</h1>
        {health && <span className={`badge ${health === "ok" ? "ok" : "warn"}`}>{health}</span>}
      </div>
      <div className="notice">
        <strong>Статус: частично / code-managed</strong>
        <p style={{ margin: "8px 0 0" }}>{description}</p>
        <p className="muted" style={{ fontSize: 12, marginBottom: 0 }}>
          Раздел не имитирует работу: показан реальный статус интеграции.
          Runtime-параметры этого модуля доступны в «Настройки».
        </p>
      </div>
    </>
  );
}
