import { useEffect, useRef } from "react";
import { auth } from "../api/auth";
import type { StreamOptions } from "../hooks/useEventStream";

type Listener = (type: string, data: unknown) => void;
type Options<T> = Pick<StreamOptions<T>, "types" | "onOpen" | "onEvent">;
const streams = new Map<
  string,
  {
    source: EventSource;
    listeners: Map<string, Set<Listener>>;
    onOpen: Set<() => void>;
  }
>();

function profileStream(profile: string) {
  const existing = streams.get(profile);
  if (existing) return existing;
  const source = new EventSource(`/api/profiles/${encodeURIComponent(profile)}/events`, {
    withCredentials: true,
  });
  const stream = {
    source,
    listeners: new Map<string, Set<Listener>>(),
    onOpen: new Set<() => void>(),
  };
  source.onopen = () => {
    for (const open of stream.onOpen) open();
  };
  source.onerror = () => {
    if (source.readyState === EventSource.CLOSED && stream.onOpen.size > 0) {
      void fetch("/api/profiles", { credentials: "same-origin" }).then((r) => {
        if (r.status === 401) auth.markSignedOut();
      });
    }
  };
  streams.set(profile, stream);
  return stream;
}

/** Share a profile's live stream until its last listener unmounts. */
export function useProfileEventListener<T>(profile: string, options: Options<T>): void {
  const opts = useRef(options);
  useEffect(() => {
    opts.current = options;
  });
  const typesKey = options.types.join(",");
  useEffect(() => {
    const { source, listeners, onOpen } = profileStream(profile);
    const open = () => opts.current.onOpen?.();
    const call: Listener = (type, data) => {
      opts.current.onEvent(type, data as T);
    };
    const types = typesKey.split(",");
    for (const type of types) {
      let callbacks = listeners.get(type);
      if (callbacks === undefined) {
        const subscribers = new Set<Listener>();
        listeners.set(type, subscribers);
        source.addEventListener(type, (event: MessageEvent<string>) => {
          if (subscribers.size === 0) return;
          const data: unknown = JSON.parse(event.data);
          for (const subscriber of subscribers) subscriber(type, data);
        });
        callbacks = subscribers;
      }
      callbacks.add(call);
    }
    onOpen.add(open);
    if (source.readyState === EventSource.OPEN) open();
    return () => {
      for (const type of types) listeners.get(type)?.delete(call);
      onOpen.delete(open);
      if (onOpen.size === 0) {
        streams.delete(profile);
        source.close();
      }
    };
  }, [profile, typesKey]);
}
