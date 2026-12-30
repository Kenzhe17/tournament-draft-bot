import { useCallback, useReducer } from "react";
import type { EditorState } from "./types";

const MAX_HISTORY = 100;
const COALESCE_MS = 900;

interface History {
  past: EditorState[];
  present: EditorState;
  future: EditorState[];
  lastKey: string | null;
  lastAt: number;
}

type Action =
  | { type: "set"; fn: (s: EditorState) => EditorState; key: string | null; at: number }
  | { type: "undo" }
  | { type: "redo" }
  | { type: "replace"; next: EditorState };

function reducer(h: History, a: Action): History {
  switch (a.type) {
    case "set": {
      const next = a.fn(h.present);
      if (next === h.present) return h;
      // Typing in one field within a short window counts as a single undo step.
      const merge = a.key !== null && a.key === h.lastKey && a.at - h.lastAt < COALESCE_MS;
      return {
        past: merge ? h.past : [...h.past, h.present].slice(-MAX_HISTORY),
        present: next,
        future: [],
        lastKey: a.key,
        lastAt: a.at,
      };
    }
    case "undo": {
      const prev = h.past[h.past.length - 1];
      if (!prev) return h;
      return {
        past: h.past.slice(0, -1),
        present: prev,
        future: [h.present, ...h.future],
        lastKey: null,
        lastAt: 0,
      };
    }
    case "redo": {
      const next = h.future[0];
      if (!next) return h;
      return {
        past: [...h.past, h.present],
        present: next,
        future: h.future.slice(1),
        lastKey: null,
        lastAt: 0,
      };
    }
    case "replace":
      return { past: [], present: a.next, future: [], lastKey: null, lastAt: 0 };
  }
}

export function useEditorHistory(initial: EditorState) {
  const [h, dispatch] = useReducer(reducer, {
    past: [],
    present: initial,
    future: [],
    lastKey: null,
    lastAt: 0,
  });

  const update = useCallback((fn: (s: EditorState) => EditorState, key: string | null = null) => {
    dispatch({ type: "set", fn, key, at: Date.now() });
  }, []);
  const undo = useCallback(() => dispatch({ type: "undo" }), []);
  const redo = useCallback(() => dispatch({ type: "redo" }), []);
  const replace = useCallback((next: EditorState) => dispatch({ type: "replace", next }), []);

  return {
    state: h.present,
    canUndo: h.past.length > 0,
    canRedo: h.future.length > 0,
    update,
    undo,
    redo,
    replace,
  };
}
