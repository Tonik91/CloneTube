import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import { Icon } from "../Icon";
import { PLAYBACK_RATES } from "../preferenceModel";

type Menu = "main" | "speed" | "quality";

function speedLabel(value: number) {
  return value === 1 ? "Обычная (1×)" : `${value}×`;
}

export function PlayerSettings({ speed, onSpeedChange, quality, options, onQualityChange,
  autoplayNext, onAutoplayNextChange }: {
  speed: number;
  onSpeedChange: (value: number) => void;
  quality: string;
  options: readonly { value: string; label: string }[];
  onQualityChange: (value: string) => void;
  autoplayNext: boolean;
  onAutoplayNextChange: (enabled: boolean) => void;
}) {
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const lastSubmenu = useRef<Exclude<Menu, "main">>("speed");
  const [menu, setMenu] = useState<Menu | null>(null);
  const screen = menu === "quality" && !options.length ? "main" : menu;

  useLayoutEffect(() => {
    const container = panel.current;
    if (!container) return;
    const preferred = screen === "main"
      ? container.querySelector<HTMLButtonElement>(`[data-submenu="${lastSubmenu.current}"]`)
      : container.querySelector<HTMLButtonElement>('[aria-checked="true"]');
    (preferred ?? container.querySelector("button"))?.focus();
  }, [screen]);

  const open = screen !== null;
  useEffect(() => {
    if (!open) return;
    function closeAndRestoreFocus() {
      trigger.current?.focus({ preventScroll: true });
      setMenu(null);
    }
    function closeOutside(event: PointerEvent | FocusEvent) {
      if (!(event.target instanceof Node)) return;
      if (!panel.current?.contains(event.target) && !trigger.current?.contains(event.target)) setMenu(null);
    }
    function closeWithEscape(event: globalThis.KeyboardEvent) {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      event.preventDefault();
      closeAndRestoreFocus();
    }
    function closeAfterFullscreen() {
      if (!document.fullscreenElement) closeAndRestoreFocus();
    }
    document.addEventListener("pointerdown", closeOutside);
    document.addEventListener("focusin", closeOutside);
    document.addEventListener("keydown", closeWithEscape);
    document.addEventListener("fullscreenchange", closeAfterFullscreen);
    return () => {
      document.removeEventListener("pointerdown", closeOutside);
      document.removeEventListener("focusin", closeOutside);
      document.removeEventListener("keydown", closeWithEscape);
      document.removeEventListener("fullscreenchange", closeAfterFullscreen);
    };
  }, [open]);

  function openSubmenu(next: Exclude<Menu, "main">) {
    lastSubmenu.current = next;
    setMenu(next);
  }

  function navigate(event: KeyboardEvent<HTMLDivElement>) {
    const entries = Array.from(event.currentTarget.querySelectorAll("button"));
    const index = entries.findIndex((entry) => entry === event.target);
    if (event.key === "ArrowLeft" && screen !== "main") {
      event.preventDefault();
      setMenu("main");
      return;
    }
    const next = {
      ArrowDown: (index + 1) % entries.length,
      ArrowUp: (index - 1 + entries.length) % entries.length,
      Home: 0,
      End: entries.length - 1,
    }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    entries[next]?.focus();
  }

  const title = screen === "speed" ? "Скорость" : screen === "quality" ? "Качество" : "Настройки";
  return <>
    <button ref={trigger} className="hls-player__control hls-player__settings-trigger" type="button" aria-label="Настройки"
      title="Настройки" aria-haspopup="menu" aria-expanded={open} aria-controls={open ? id : undefined}
      onClick={() => {
        if (!open) lastSubmenu.current = "speed";
        setMenu(open ? null : "main");
      }}>
      <Icon name="settings" />
    </button>
    {open && <div ref={panel} id={id} role="menu" aria-label={title} data-player-settings
      className="hls-player__settings-menu" onKeyDown={navigate}>
      {screen === "main" ? <>
        <button type="button" role="menuitem" data-submenu="speed" tabIndex={-1}
          aria-label="Скорость" onClick={() => openSubmenu("speed")}>
          Скорость <small>{speedLabel(speed)}</small><Icon name="chevronRight" />
        </button>
        {options.length > 0 && <button type="button" role="menuitem" data-submenu="quality" tabIndex={-1}
          aria-label="Качество" onClick={() => openSubmenu("quality")}>
          Качество <small>{options.find(({ value }) => value === quality)?.label}</small><Icon name="chevronRight" />
        </button>}
        <button type="button" role="menuitemcheckbox" aria-checked={autoplayNext} tabIndex={-1}
          className="hls-player__autoplay-next" onClick={() => onAutoplayNextChange(!autoplayNext)}>
          Автопереход <span aria-hidden="true" />
        </button>
      </> : <>
        <button className="hls-player__settings-back" type="button" role="menuitem" tabIndex={-1}
          aria-label="Назад к настройкам" onClick={() => setMenu("main")}>
          <Icon name="chevronLeft" /> {title}
        </button>
        {screen === "speed" ? PLAYBACK_RATES.map((value) => <button key={value} type="button" role="menuitemradio"
          aria-checked={speed === value} tabIndex={-1} onClick={() => {
            onSpeedChange(value);
            setMenu("main");
          }}>
          {speed === value && <Icon name="check" />}{speedLabel(value)}
        </button>) : options.map(({ value, label }) => <button key={value} type="button" role="menuitemradio"
          aria-checked={quality === value} tabIndex={-1} onClick={() => {
            onQualityChange(value);
            setMenu("main");
          }}>
          {quality === value && <Icon name="check" />}{label}
        </button>)}
      </>}
    </div>}
  </>;
}
