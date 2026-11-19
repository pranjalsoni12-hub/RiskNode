"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { errorText } from "./api/client";

export interface Resource<T> {
  data: T | undefined;
  error: string | null;
  loading: boolean;
  reload: () => Promise<void>;
}

/** Load once per key and on demand. Errors become text; data from the last success is kept. */
export function useResource<T>(load: () => Promise<T>, key: string): Resource<T> {
  const [data, setData] = useState<T>();
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const loader = useRef(load);
  loader.current = load;

  const reload = useCallback(async () => {
    try {
      setData(await loader.current());
      setError(null);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    setLoading(true);
    void reload();
  }, [key, reload]);

  return { data, error, loading, reload };
}

/** Call `tick` every `ms` while `active`. */
export function usePolling(tick: () => void, ms: number, active: boolean) {
  const saved = useRef(tick);
  saved.current = tick;
  useEffect(() => {
    if (!active) return;
    const id = setInterval(() => saved.current(), ms);
    return () => clearInterval(id);
  }, [ms, active]);
}

/** Print every collapsed <details> expanded (Cmd+P fires beforeprint), then restore them. */
export function usePrintExpanded() {
  useEffect(() => {
    let opened: HTMLDetailsElement[] = [];
    const before = () => { // may fire more than once before afterprint: keep every section it opened
      const closed = Array.from(document.querySelectorAll<HTMLDetailsElement>("details:not([open])"));
      closed.forEach((d) => { d.open = true; });
      opened = [...opened, ...closed];
    };
    const after = () => {
      opened.forEach((d) => { d.open = false; });
      opened = [];
    };
    window.addEventListener("beforeprint", before);
    window.addEventListener("afterprint", after);
    return () => {
      window.removeEventListener("beforeprint", before);
      window.removeEventListener("afterprint", after);
    };
  }, []);
}
