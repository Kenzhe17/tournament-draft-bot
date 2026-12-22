// Discord message timestamps: <t:UNIX:STYLE>.

export interface TimestampFormat {
  style: string | null;
  label: string;
  tag: string;
  preview: string;
}

const fmt = (opts: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat("ru-RU", opts);

function relative(date: Date, now: Date): string {
  const diff = Math.round((date.getTime() - now.getTime()) / 1000);
  const rtf = new Intl.RelativeTimeFormat("ru", { numeric: "auto" });
  const abs = Math.abs(diff);
  if (abs < 60) return rtf.format(diff, "second");
  if (abs < 3600) return rtf.format(Math.round(diff / 60), "minute");
  if (abs < 86400) return rtf.format(Math.round(diff / 3600), "hour");
  if (abs < 86400 * 30) return rtf.format(Math.round(diff / 86400), "day");
  if (abs < 86400 * 365) return rtf.format(Math.round(diff / (86400 * 30)), "month");
  return rtf.format(Math.round(diff / (86400 * 365)), "year");
}

export function buildTimestampFormats(date: Date, now: Date): TimestampFormat[] {
  const unix = Math.floor(date.getTime() / 1000);
  const tag = (s: string) => `<t:${unix}:${s}>`;
  return [
    { style: "R", label: "Относительное", tag: tag("R"), preview: relative(date, now) },
    {
      style: "f",
      label: "Дата и время",
      tag: tag("f"),
      preview: fmt({ dateStyle: "long", timeStyle: "short" }).format(date),
    },
    {
      style: "F",
      label: "Полные дата и время",
      tag: tag("F"),
      preview: fmt({ dateStyle: "full", timeStyle: "short" }).format(date),
    },
    { style: "t", label: "Время", tag: tag("t"), preview: fmt({ timeStyle: "short" }).format(date) },
    {
      style: "T",
      label: "Время с секундами",
      tag: tag("T"),
      preview: fmt({ timeStyle: "medium" }).format(date),
    },
    { style: "D", label: "Дата", tag: tag("D"), preview: fmt({ dateStyle: "long" }).format(date) },
    {
      style: "d",
      label: "Короткая дата",
      tag: tag("d"),
      preview: fmt({ dateStyle: "short" }).format(date),
    },
    { style: null, label: "Секунды Unix", tag: String(unix), preview: `${unix} (Unix-время)` },
  ];
}

/** Value for <input type="datetime-local">, in the user's timezone. */
export function toLocalInput(date: Date): string {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${p(date.getMonth() + 1)}-${p(date.getDate())}T${p(date.getHours())}:${p(date.getMinutes())}:${p(date.getSeconds())}`;
}
