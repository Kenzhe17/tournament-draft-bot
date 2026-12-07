export type Metric = { status: string; latency_ms: number | null };
export type Heartbeat = { status: string; age_seconds: number | null };
export type Process = { rss_bytes: number | null; cpu_percent_one_core: number | null; collector_uptime_seconds: number | null; process_uptime_seconds: number | null };
export type DiagnosticsReport = { observed_at: string; panel: Process; postgres: Metric;
  bot: { heartbeat: Heartbeat; process: Process; redis: Metric; gateway: Metric };
  tasks: Record<string, Heartbeat>; presence: Heartbeat; discord_rest: Metric };
