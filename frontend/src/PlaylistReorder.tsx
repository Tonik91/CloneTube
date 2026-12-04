import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { KeyboardEvent, MouseEvent, PointerEvent } from "react";

type Move = { from: number; to: number };
type PointerDrag = { id: number; start: number; y: number; active: boolean };
type Item = { id: string; title: string };

export function usePlaylistReorder(items: readonly Item[], disabled: boolean, onMove: (from: number, to: number) => void) {
  const list = useRef<HTMLOListElement>(null);
  const moveRef = useRef<Move | null>(null);
  const pointer = useRef<PointerDrag | null>(null);
  const frame = useRef<number | undefined>(undefined);
  const keyboardFocus = useRef<HTMLButtonElement | null>(null);
  const [move, setMove] = useState<Move | null>(null);

  function update(next: Move | null) {
    moveRef.current = next;
    setMove(next);
  }

  function release() {
    pointer.current = null;
    if (frame.current !== undefined) cancelAnimationFrame(frame.current);
    frame.current = undefined;
    update(null);
  }

  useEffect(() => () => {
    if (frame.current !== undefined) cancelAnimationFrame(frame.current);
  }, []);

  useLayoutEffect(() => {
    const handle = keyboardFocus.current;
    if (!handle) return;
    keyboardFocus.current = null;
    if (handle.isConnected && document.activeElement === document.body) handle.focus({ preventScroll: true });
  }, [items]);

  function positionAt(from: number, y: number) {
    const rows = Array.from(list.current?.children ?? []).filter((_, index) => index !== from);
    const index = rows.findIndex((row) => {
      const { top, height } = row.getBoundingClientRect();
      return y < top + height / 2;
    });
    return index === -1 ? rows.length : index;
  }

  function updateFromPointer(from: number, y: number) {
    const to = positionAt(from, y);
    if (moveRef.current?.to !== to) update({ from, to });
  }

  function scrollDuringDrag(from: number) {
    const drag = pointer.current;
    if (!drag?.active) return;
    const edge = 64;
    const distance = drag.y < edge ? drag.y - edge : Math.max(0, drag.y - window.innerHeight + edge);
    if (distance) {
      const speed = Math.sign(distance) * Math.min(20, Math.ceil(Math.abs(distance) / 4));
      window.scrollBy({ top: speed, behavior: "instant" });
      updateFromPointer(from, drag.y);
    }
    frame.current = requestAnimationFrame(() => scrollDuringDrag(from));
  }

  function toggle(from: number, handle: HTMLButtonElement) {
    if (disabled || pointer.current) return;
    const current = moveRef.current;
    if (current?.from === from) {
      release();
      if (from !== current.to) {
        keyboardFocus.current = handle;
        onMove(from, current.to);
      }
    } else update({ from, to: from });
  }

  const remaining = move && items.filter((_, index) => index !== move.from);
  const target = move && move.to !== move.from && remaining
    ? remaining[move.to] ?? remaining.at(-1) : undefined;

  function handle(index: number) {
    return {
      "aria-disabled": disabled,
      "aria-pressed": move?.from === index,
      onClick(event: MouseEvent<HTMLButtonElement>) {
        if (event.detail === 0) toggle(index, event.currentTarget);
      },
      onBlur() {
        if (!pointer.current && moveRef.current?.from === index) release();
      },
      onKeyDown(event: KeyboardEvent<HTMLButtonElement>) {
        const current = moveRef.current;
        if (event.key === "Escape" && (current || pointer.current)) {
          event.preventDefault();
          release();
          return;
        }
        if (event.key === " " || event.key === "Enter") {
          event.preventDefault();
          if (!event.repeat) toggle(index, event.currentTarget);
          return;
        }
        if (disabled || pointer.current || current?.from !== index) return;
        const next = {
          ArrowUp: current.to - 1,
          ArrowDown: current.to + 1,
          Home: 0,
          End: items.length - 1,
        }[event.key];
        if (next === undefined) return;
        event.preventDefault();
        const to = Math.max(0, Math.min(next, items.length - 1));
        if (current.to !== to) {
          update({ from: index, to });
          list.current?.children[to]?.scrollIntoView({ block: "nearest" });
        }
      },
      onPointerDown(event: PointerEvent<HTMLButtonElement>) {
        if (disabled || pointer.current || !event.isPrimary || event.button !== 0) return;
        if (moveRef.current) release();
        pointer.current = { id: event.pointerId, start: event.clientY, y: event.clientY, active: false };
        event.currentTarget.setPointerCapture(event.pointerId);
      },
      onPointerMove(event: PointerEvent<HTMLButtonElement>) {
        const drag = pointer.current;
        if (!drag || drag.id !== event.pointerId) return;
        if (disabled) return release();
        drag.y = event.clientY;
        if (!drag.active) {
          if (Math.abs(drag.y - drag.start) < 5) return;
          drag.active = true;
          update({ from: index, to: index });
          frame.current = requestAnimationFrame(() => scrollDuringDrag(index));
        }
        updateFromPointer(index, drag.y);
      },
      onPointerUp(event: PointerEvent<HTMLButtonElement>) {
        const drag = pointer.current;
        if (!drag || drag.id !== event.pointerId) return;
        release();
        if (drag.active && !disabled) onMove(index, positionAt(index, event.clientY));
      },
      onLostPointerCapture(event: PointerEvent<HTMLButtonElement>) {
        if (pointer.current?.id === event.pointerId) release();
      },
    };
  }

  return {
    list, move, handle,
    dropMarker: (id: string) => target?.id === id && move && remaining
      ? move.to === remaining.length ? "after" : "before" : undefined,
  };
}
