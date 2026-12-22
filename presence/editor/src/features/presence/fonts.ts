// Unicode "fonts": letters are swapped for look-alike symbols. Works for Latin letters and digits.

export type FontSafety = "safe" | "usually" | "risky";

export interface FontStyle {
  id: string;
  label: string;
  safety: FontSafety;
  apply: (text: string) => string;
}

const SMALL_CAPS = "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ";
const smallCapsChars = [...SMALL_CAPS];

/** Brings styled text back to ordinary letters. */
export function toPlain(text: string): string {
  let out = "";
  for (const ch of text.normalize("NFKC")) {
    const i = smallCapsChars.indexOf(ch);
    out += i >= 0 && ch !== "x" ? String.fromCharCode(97 + i) : ch;
  }
  return out;
}

function shift(
  upper: number | null,
  lower: number | null,
  digit: number | null,
  exceptions: Record<string, string> = {},
) {
  return (text: string) => {
    let out = "";
    for (const ch of toPlain(text)) {
      const ex = exceptions[ch];
      const code = ch.charCodeAt(0);
      if (ex) out += ex;
      else if (upper !== null && ch >= "A" && ch <= "Z")
        out += String.fromCodePoint(upper + code - 65);
      else if (lower !== null && ch >= "a" && ch <= "z")
        out += String.fromCodePoint(lower + code - 97);
      else if (digit !== null && ch >= "0" && ch <= "9")
        out += String.fromCodePoint(digit + code - 48);
      else out += ch;
    }
    return out;
  };
}

function smallCaps(text: string): string {
  let out = "";
  for (const ch of toPlain(text)) {
    const lower = ch.toLowerCase();
    const i = lower >= "a" && lower <= "z" ? lower.charCodeAt(0) - 97 : -1;
    out += i >= 0 ? (smallCapsChars[i] ?? ch) : ch;
  }
  return out;
}

export const FONT_STYLES: FontStyle[] = [
  { id: "plain", label: "Обычный текст (сброс)", safety: "safe", apply: toPlain },
  { id: "small-caps", label: "Малые прописные", safety: "usually", apply: smallCaps },
  { id: "bold-sans", label: "Жирный", safety: "usually", apply: shift(0x1d5d4, 0x1d5ee, 0x1d7ec) },
  { id: "italic-sans", label: "Курсив", safety: "usually", apply: shift(0x1d608, 0x1d622, null) },
  {
    id: "bold-italic",
    label: "Жирный курсив",
    safety: "usually",
    apply: shift(0x1d63c, 0x1d656, null),
  },
  {
    id: "serif-bold",
    label: "Жирный с засечками",
    safety: "usually",
    apply: shift(0x1d400, 0x1d41a, 0x1d7ce),
  },
  {
    id: "serif-italic",
    label: "Курсив с засечками",
    safety: "risky",
    apply: shift(0x1d434, 0x1d44e, null, { h: "ℎ" }),
  },
  {
    id: "serif-bold-italic",
    label: "Жирный курсив с засечками",
    safety: "risky",
    apply: shift(0x1d468, 0x1d482, null),
  },
  {
    id: "mono",
    label: "Моноширинный",
    safety: "usually",
    apply: shift(0x1d670, 0x1d68a, 0x1d7f6),
  },
  { id: "fullwidth", label: "Широкий", safety: "risky", apply: shift(0xff21, 0xff41, 0xff10) },
  {
    id: "script-bold",
    label: "Рукописный жирный",
    safety: "risky",
    apply: shift(0x1d4d0, 0x1d4ea, null),
  },
  {
    id: "fraktur-bold",
    label: "Готический",
    safety: "risky",
    apply: shift(0x1d56c, 0x1d586, null),
  },
  {
    id: "double-struck",
    label: "Двойной контур",
    safety: "risky",
    apply: shift(0x1d538, 0x1d552, 0x1d7d8, {
      C: "ℂ",
      H: "ℍ",
      N: "ℕ",
      P: "ℙ",
      Q: "ℚ",
      R: "ℝ",
      Z: "ℤ",
    }),
  },
  { id: "circled", label: "В кружках", safety: "risky", apply: shift(0x24b6, 0x24d0, null) },
];

export const SAFETY_LABEL: Record<FontSafety, string> = {
  safe: "Безопасно",
  usually: "Обычно работает",
  risky: "Может сломаться",
};
