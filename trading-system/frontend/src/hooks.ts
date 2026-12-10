import { useCallback, useEffect, useRef, useState } from "react";
import { api, getToken } from "./api";

/** Poll a GET endpoint. Returns data, error and a manual reload. */
export const usePoll = <T,>(path: string | null, intervalMs = 5000) => {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const alive = useRef(true);

  const load = useCallback(async () => {
    if (!path) return;
    try {
      const d = await api.get<T>(path);
      if (alive.current) {
        setData(d);
        setError(null);
      }
    } catch (e) {
      if (alive.current) setError((e as Error).message);
    }
  }, [path]);

  useEffect(() => {
    alive.current = true;
    void load();
    const id = window.setInterval(() => void load(), intervalMs);
    return () => {
      alive.current = false;
      window.clearInterval(id);
    };
  }, [load, intervalMs]);

  return { data, error, reload: load };
};

export type BusEvent = { kind: string; level: string; data: Record<string, unknown> };

/** Live server events over WebSocket, reconnecting. Keeps the last 50. */
export const useEvents = () => {
  const [events, setEvents] = useState<BusEvent[]>([]);
  useEffect(() => {
    let ws: WebSocket | null = null;
    let stop = false;
    let retry: number | undefined;
    const connect = () => {
      const proto = window.location.protocol === "https:" ? "wss" : "ws";
      ws = new WebSocket(`${proto}://${window.location.host}/api/ws?token=${encodeURIComponent(getToken() ?? "")}`);
      ws.onmessage = (m) => {
        const e = JSON.parse(m.data as string) as BusEvent;
        if (e.kind !== "ping") setEvents((prev) => [e, ...prev].slice(0, 50));
      };
      ws.onclose = () => {
        if (!stop) retry = window.setTimeout(connect, 3000);
      };
    };
    connect();
    return () => {
      stop = true;
      window.clearTimeout(retry);
      ws?.close();
    };
  }, []);
  return events;
};
