import Hls from "hls.js";
import { useCallback, useEffect, useEffectEvent, useLayoutEffect, useRef, useState } from "react";
import type { CSSProperties, MouseEvent } from "react";
import { Icon } from "../Icon";
import { usePreferences } from "../preferences";
import { displayedVolume, initialPlaybackAudio, setPlaybackVolume } from "./audioPreferences";
import { createPlaybackClock } from "./playbackClock";
import { PlayerSettings } from "./PlayerSettings";
import { preferredVariant } from "./qualityPreference";
import { isDoubleSurfacePress, surfacePressDelay } from "./surfacePress";
import type { SurfacePress } from "./surfacePress";
import "./player.css";

type Variant = {
  label: string;
  width: number;
  height: number;
  playlist_url: string;
};

type PlayerProps = {
  masterUrl: string;
  variants: readonly Variant[];
  posterUrl: string;
  title: string;
  nextVideo?: {
    id: string;
    title: string;
    navigate: (signal: AbortSignal) => Promise<void>;
  };
  onPlayback?: (elapsedMs: number) => void;
  queueControls?: {
    canGoBack: boolean;
    canGoForward: boolean;
    onPrevious: () => void;
    onNext: () => void;
  };
};

type FullscreenVideo = HTMLVideoElement & {
  webkitDisplayingFullscreen?: boolean;
  webkitEnterFullscreen?: () => void;
  webkitExitFullscreen?: () => void;
};
type PendingPress = { press: SurfacePress; timer: number; run: () => void };
type SurfaceAction = "playback" | "reveal" | "dismiss-settings";

const AUTO = "auto";
const AUTO_ADVANCE_DELAY = 3000;
const UNAVAILABLE = "Не удалось воспроизвести видео.";
const INTERACTIVE = "a[href], area[href], button, input, select, textarea, summary, audio[controls], video[controls], iframe, [tabindex]:not([tabindex='-1']), [role='button'], [role='link'], [role='textbox'], [role='combobox'], [role='slider'], [role='checkbox'], [role='radio'], [role='switch'], [role='tab'], [role='option'], [role^='menuitem']";

function formatTime(seconds: number) {
  const whole = Math.floor(seconds);
  const hours = Math.floor(whole / 3600);
  const minutes = Math.floor(whole / 60) % 60;
  const remainder = String(whole % 60).padStart(2, "0");
  return hours ? `${hours}:${String(minutes).padStart(2, "0")}:${remainder}` : `${minutes}:${remainder}`;
}

export function HlsPlayer(props: PlayerProps) {
  const [attempt, setAttempt] = useState(0);
  return <Player
    key={`${props.masterUrl}:${attempt}`}
    {...props}
    retry={() => setAttempt((value) => value + 1)}
  />;
}

function Player({ masterUrl, variants, posterUrl, title, nextVideo, onPlayback, queueControls, retry }: PlayerProps & { retry: () => void }) {
  const { preferences, update } = usePreferences();
  const [defaults] = useState(() => ({
    audio: initialPlaybackAudio(preferences),
    speed: preferences.playback_rate,
    quality: preferences.quality,
    autoplay: preferences.autoplay,
  }));
  const regionRef = useRef<HTMLElement>(null);
  const videoRef = useRef<FullscreenVideo>(null);
  const startRef = useRef<HTMLButtonElement>(null);
  const surfaceAction = useRef<SurfaceAction>("playback");
  const surfacePointer = useRef("mouse");
  const pendingPress = useRef<PendingPress | null>(null);
  const hideTimer = useRef<number | undefined>(undefined);
  const changeQuality = useRef<((label: string) => void) | null>(null);
  const [manualOptions, setManualOptions] = useState<readonly Variant[]>([]);
  const [quality, setQuality] = useState(AUTO);
  const [buffering, setBuffering] = useState(true);
  const [error, setError] = useState("");
  const [needsPlay, setNeedsPlay] = useState(!defaults.autoplay);
  const [playing, setPlaying] = useState(false);
  const [controlsVisible, setControlsVisible] = useState(true);
  const [fullscreen, setFullscreen] = useState(false);
  const [canFullscreen, setCanFullscreen] = useState(false);
  const [speed, setSpeed] = useState<number>(defaults.speed);
  const [audio, setAudio] = useState(defaults.audio);
  const currentAudio = useRef(defaults.audio);
  const playbackRequested = useRef(false);
  const ending = useRef<"playing" | "ended" | "counting-down">("playing");
  const advanceRequest = useRef<AbortController>(null);
  const [ended, setEnded] = useState(false);
  const [position, setPosition] = useState(0);
  const [duration, setDuration] = useState(0);
  const [clock] = useState(createPlaybackClock);

  function samplePlayback(video: HTMLVideoElement, stop = false) {
    if (video.seeking) {
      clock.discard();
      return;
    }
    const timestamp = performance.now();
    const elapsed = stop
      ? clock.stop(video.currentTime, timestamp, video.playbackRate)
      : clock.sample(video.currentTime, timestamp, video.playbackRate);
    if (elapsed > 0) onPlayback?.(elapsed);
  }

  const publishAudio = useCallback(({ volume, muted }: HTMLVideoElement) => {
    if (currentAudio.current.volume === volume && currentAudio.current.muted === muted) return;
    currentAudio.current = { volume, muted };
    setAudio(currentAudio.current);
    if (preferences.remember_volume) update({ last_volume: volume, last_muted: muted });
  }, [preferences.remember_volume, update]);

  const toggleMute = useCallback(() => {
    const video = videoRef.current;
    if (!video) return;
    video.muted = !video.muted;
    publishAudio(video);
  }, [publishAudio]);

  function showControls() {
    window.clearTimeout(hideTimer.current);
    setControlsVisible(true);
    hideTimer.current = window.setTimeout(() => setControlsVisible(false), 2500);
  }

  const clearPendingPress = useCallback(() => {
    window.clearTimeout(pendingPress.current?.timer);
    pendingPress.current = null;
  }, []);

  useEffect(() => () => {
    window.clearTimeout(hideTimer.current);
    clearPendingPress();
  }, [clearPendingPress]);

  useEffect(() => {
    if (error) clearPendingPress();
  }, [clearPendingPress, error]);

  useEffect(() => {
    const video = videoRef.current;
    if (!video) return;
    video.volume = defaults.audio.volume;
    video.muted = defaults.audio.muted;
    video.defaultPlaybackRate = defaults.speed;
    video.playbackRate = defaults.speed;
  }, [defaults]);

  useEffect(() => {
    if (!videoRef.current) return;
    const video = videoRef.current;
    let hls: Hls | null = null;
    let disposed = false;
    let usingPreferredNativeVariant = false;

    function dispose() {
      if (disposed) return;
      disposed = true;
      changeQuality.current = null;
      video.removeEventListener("canplay", tryAutoplay);
      video.removeEventListener("error", handleError);
      video.pause();
      hls?.destroy();
      video.removeAttribute("src");
      video.load();
    }

    function fail(message = UNAVAILABLE) {
      if (disposed) return;
      dispose();
      setBuffering(false);
      setError(message);
    }

    function tryAutoplay() {
      if (playbackRequested.current || !video.paused) return;
      void video.play().catch((reason: unknown) => {
        if (!disposed && video.paused && !(reason instanceof DOMException && reason.name === "AbortError")) {
          setNeedsPlay(true);
        }
      });
    }

    function handleError() {
      // hls.js can recover MSE decoding errors. Let its error handler decide first.
      if (hls) return;
      if (usingPreferredNativeVariant && video.readyState < HTMLMediaElement.HAVE_METADATA) {
        usingPreferredNativeVariant = false;
        video.src = masterUrl;
      } else fail();
    }

    video.addEventListener("error", handleError);
    if (defaults.autoplay) video.addEventListener("canplay", tryAutoplay, { once: true });

    if (Hls.isSupported()) {
      hls = new Hls();
      const engine = hls;
      let recoveredMedia = false;
      let pendingLevel: number | null = null;
      let selectedLabel = AUTO;

      function levelFor(variant: Variant) {
        const url = new URL(variant.playlist_url, window.location.href).href;
        return engine.levels.findIndex((level) => level.width === variant.width
          && level.height === variant.height && level.url.includes(url));
      }

      function updateOptions() {
        const options = variants.filter((variant) => levelFor(variant) >= 0);
        setManualOptions(options);
        if (selectedLabel !== AUTO && !options.some((variant) => variant.label === selectedLabel)) {
          pendingLevel = null;
          engine.loadLevel = -1;
          selectedLabel = AUTO;
          setQuality(AUTO);
        }
        return options;
      }

      engine.on(Hls.Events.MANIFEST_PARSED, () => {
        const initial = preferredVariant(updateOptions(), defaults.quality);
        if (!initial) return;
        const index = levelFor(initial);
        engine.startLevel = index;
        engine.loadLevel = index;
        selectedLabel = initial.label;
        setQuality(initial.label);
      });
      engine.on(Hls.Events.LEVELS_UPDATED, updateOptions);
      engine.on(Hls.Events.FRAG_BUFFERED, (_event, { frag }) => {
        const position = video.currentTime;
        if (frag.type !== "main" || frag.level !== pendingLevel ||
            position < frag.start || position >= frag.end) return;
        pendingLevel = null;
        // Flush decoded frames retained by the browser after the HLS buffer was replaced.
        video.currentTime = Math.min(position + 0.001, frag.end);
      });
      engine.on(Hls.Events.ERROR, (_event, data) => {
        if (!data.fatal) return;
        if (data.type === Hls.ErrorTypes.MEDIA_ERROR && !recoveredMedia) {
          recoveredMedia = true;
          engine.recoverMediaError();
          return;
        }
        fail();
      });
      changeQuality.current = (label) => {
        if (label === AUTO) {
          pendingLevel = null;
          engine.loadLevel = -1;
        } else {
          const variant = variants.find((option) => option.label === label);
          if (!variant) return;
          const index = levelFor(variant);
          if (index < 0) return;
          pendingLevel = index;
          // Keep the video source and playback state while hls.js replaces its buffer.
          engine.currentLevel = index;
        }
        selectedLabel = label;
        setQuality(label);
      };
      engine.loadSource(masterUrl);
      engine.attachMedia(video);
    } else if (video.canPlayType("application/vnd.apple.mpegurl")) {
      const preferred = preferredVariant(variants, defaults.quality);
      usingPreferredNativeVariant = !!preferred;
      video.src = preferred?.playlist_url ?? masterUrl;
    } else {
      fail("Этот браузер не поддерживает воспроизведение HLS.");
    }

    return dispose;
  }, [defaults, masterUrl, variants]);

  useEffect(() => {
    const video = videoRef.current;
    setCanFullscreen(Boolean(
      (regionRef.current?.requestFullscreen && document.fullscreenEnabled) || video?.webkitEnterFullscreen,
    ));

    function updateFullscreen() {
      setFullscreen(document.fullscreenElement === regionRef.current || video?.webkitDisplayingFullscreen === true);
    }
    document.addEventListener("fullscreenchange", updateFullscreen);
    video?.addEventListener("webkitbeginfullscreen", updateFullscreen);
    video?.addEventListener("webkitendfullscreen", updateFullscreen);
    return () => {
      document.removeEventListener("fullscreenchange", updateFullscreen);
      video?.removeEventListener("webkitbeginfullscreen", updateFullscreen);
      video?.removeEventListener("webkitendfullscreen", updateFullscreen);
    };
  }, []);

  const cancelAdvance = useCallback(() => {
    advanceRequest.current?.abort();
    setEnded(false);
  }, []);
  const advance = ended && preferences.autoplay_next && !error ? nextVideo : undefined;
  const navigateNext = useEffectEvent(async (videoId: string, signal: AbortSignal) => {
    if (advance?.id !== videoId || signal.aborted) return;
    try {
      await advance.navigate(signal);
    } catch {
      // A stale candidate or a network failure must leave the current video open.
    } finally {
      if (!signal.aborted) cancelAdvance();
    }
  });
  useLayoutEffect(() => {
    if (!preferences.autoplay_next || error) cancelAdvance();
  }, [cancelAdvance, error, preferences.autoplay_next]);

  const nextId = advance?.id;
  useLayoutEffect(() => {
    if (!nextId) return;
    if (ending.current !== "ended") {
      cancelAdvance();
      return;
    }
    ending.current = "counting-down";
    const controller = new AbortController();
    advanceRequest.current = controller;
    const timer = window.setTimeout(() => void navigateNext(nextId, controller.signal), AUTO_ADVANCE_DELAY);
    controller.signal.addEventListener("abort", () => window.clearTimeout(timer), { once: true });
    return () => {
      controller.abort();
      if (advanceRequest.current === controller) advanceRequest.current = null;
    };
  }, [cancelAdvance, nextId]);

  function changeAutoplayNext(enabled: boolean) {
    if (!enabled) cancelAdvance();
    update({ autoplay_next: enabled });
  }

  const dismissAdvance = useCallback(() => {
    cancelAdvance();
    if (regionRef.current?.contains(document.activeElement)) {
      regionRef.current.focus({ preventScroll: true });
    }
  }, [cancelAdvance]);

  const play = useCallback(() => {
    playbackRequested.current = true;
    cancelAdvance();
    void videoRef.current?.play().catch(() => setNeedsPlay(true));
  }, [cancelAdvance]);

  const togglePlayback = useCallback(() => {
    const video = videoRef.current;
    if (video?.paused) play();
    else video?.pause();
  }, [play]);

  const toggleFullscreen = useCallback(() => {
    const player = regionRef.current;
    const video = videoRef.current;
    if (player && document.fullscreenElement === player) {
      void document.exitFullscreen().catch(() => {});
    } else if (document.fullscreenElement) {
      return false;
    } else if (video?.webkitDisplayingFullscreen && video.webkitExitFullscreen) {
      video.webkitExitFullscreen();
    } else if (player?.requestFullscreen && document.fullscreenEnabled) {
      void player.requestFullscreen().catch(() => {});
    } else if (video?.webkitEnterFullscreen) {
      video.webkitEnterFullscreen();
    } else {
      return false;
    }
    return true;
  }, []);

  function activateSurface(event: MouseEvent<HTMLVideoElement>) {
    if (error) return;
    regionRef.current?.focus({ preventScroll: true });
    const action = surfaceAction.current;
    surfaceAction.current = "playback";
    const run = action === "playback" ? togglePlayback : showControls;
    if (!canFullscreen || action === "dismiss-settings" || event.detail === 0) {
      run();
      return;
    }

    const press = {
      pointerType: (event.nativeEvent as PointerEvent).pointerType || surfacePointer.current,
      time: event.timeStamp,
      x: event.clientX,
      y: event.clientY,
      detail: event.detail,
    };
    const previous = pendingPress.current;
    clearPendingPress();
    if (previous && isDoubleSurfacePress(previous.press, press)) {
      toggleFullscreen();
      return;
    }
    previous?.run();
    const timer = window.setTimeout(() => {
      pendingPress.current = null;
      run();
    }, surfacePressDelay(press.pointerType));
    pendingPress.current = { press, timer, run };
  }

  useEffect(() => {
    if (error) return;

    function keyboardControl(event: KeyboardEvent) {
      const video = videoRef.current;
      if (!video || event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey ||
          event.metaKey || event.shiftKey) return;
      if (document.querySelector("dialog[open], details[open], [data-player-settings]")) return;
      if (event.key === "Escape" && advanceRequest.current && !advanceRequest.current.signal.aborted) {
        event.preventDefault();
        dismissAdvance();
        return;
      }

      const target = event.target;
      const playerFocused = target === regionRef.current || target === video;
      if (!playerFocused && target instanceof Element &&
          ((target instanceof HTMLElement && target.isContentEditable) || target.closest(INTERACTIVE))) return;

      const key = event.key.toLowerCase();
      switch (key) {
        case "enter":
          if (!playerFocused) return;
          // Enter is an additional shortcut when the player itself has focus.
          if (!event.repeat) togglePlayback();
          break;
        case " ":
          if (!event.repeat) togglePlayback();
          break;
        case "arrowleft":
        case "arrowright": {
          if (!Number.isFinite(video.duration) || video.duration <= 0) return;
          const position = video.currentTime + (key === "arrowleft" ? -5 : 5);
          video.currentTime = Math.max(0, Math.min(position, video.duration));
          break;
        }
        case "arrowdown":
        case "arrowup": {
          const current = displayedVolume(video);
          const next = Math.max(0, Math.min(1, current + (key === "arrowdown" ? -0.1 : 0.1)));
          if (next !== current) {
            setPlaybackVolume(video, next);
            publishAudio(video);
          }
          break;
        }
        case "m":
        case "ь":
          if (!event.repeat) toggleMute();
          break;
        case "f":
        case "а":
          if (event.repeat || !toggleFullscreen()) return;
          break;
        default:
          return;
      }
      event.preventDefault();
    }

    document.addEventListener("keydown", keyboardControl);
    return () => document.removeEventListener("keydown", keyboardControl);
  }, [dismissAdvance, error, publishAudio, toggleFullscreen, toggleMute, togglePlayback]);

  const qualityOptions = manualOptions.length ? [{ value: AUTO, label: "Авто" }, ...manualOptions.map((variant) => ({
    value: variant.label,
    label: `${variant.width}×${variant.height}`,
  }))] : [];
  const playLabel = playing ? "Пауза" : "Воспроизвести";
  const muteLabel = audio.muted ? "Включить звук" : "Выключить звук";
  const volume = displayedVolume(audio);
  const fullscreenLabel = fullscreen ? "Выйти из полноэкранного режима" : "Во весь экран";

  return <section ref={regionRef} className="hls-player" aria-label="Видеоплеер" tabIndex={0}
    aria-keyshortcuts="Space Enter ArrowLeft ArrowRight ArrowUp ArrowDown M F">
    <div className="hls-player__frame" aria-busy={buffering && !error}
      onPointerMove={(event) => { if (event.pointerType !== "touch") showControls(); }}
      onPointerDown={showControls}
      onPointerLeave={(event) => { if (event.pointerType !== "touch") setControlsVisible(false); }}>
      <video
        ref={videoRef}
        aria-label={title}
        tabIndex={-1}
        playsInline
        preload="auto"
        poster={error ? undefined : posterUrl}
        data-touch-fullscreen={canFullscreen || undefined}
        onPointerDown={(event) => {
          surfacePointer.current = event.pointerType;
          surfaceAction.current = regionRef.current?.querySelector("[data-player-settings]")
            ? "dismiss-settings" : event.pointerType === "touch" && playing && !controlsVisible ? "reveal" : "playback";
        }}
        onClick={activateSurface}
        onLoadStart={() => { clock.discard(); setBuffering(true); }}
        onCanPlay={() => setBuffering(false)}
        onPlay={() => { setPlaying(true); showControls(); }}
        onPlaying={({ currentTarget: video }) => {
          ending.current = "playing";
          cancelAdvance();
          clock.resume(video.currentTime, performance.now(), video.playbackRate);
          if (startRef.current && document.activeElement === startRef.current) {
            regionRef.current?.focus({ preventScroll: true });
          }
          setNeedsPlay(false);
          setBuffering(false);
        }}
        onWaiting={({ currentTarget: video }) => {
          samplePlayback(video, true);
          if (!video.paused) setBuffering(true);
        }}
        onSeeking={() => {
          clock.discard();
          cancelAdvance();
        }}
        onSeeked={({ currentTarget: video }) => {
          if (!video.paused && video.readyState >= HTMLMediaElement.HAVE_FUTURE_DATA) {
            clock.resume(video.currentTime, performance.now(), video.playbackRate);
          }
        }}
        onPause={({ currentTarget: video }) => {
          samplePlayback(video, true);
          setPlaying(false);
          setBuffering(false);
        }}
        onEnded={({ currentTarget: video }) => {
          samplePlayback(video, true);
          setPlaying(false);
          if (ending.current === "playing") {
            ending.current = "ended";
            setEnded(preferences.autoplay_next);
          }
        }}
        onRateChange={({ currentTarget: video }) => {
          samplePlayback(video);
          setSpeed(video.playbackRate);
        }}
        onTimeUpdate={({ currentTarget: video }) => {
          samplePlayback(video);
          setPosition(video.currentTime);
        }}
        onDurationChange={(event) => {
          const value = event.currentTarget.duration;
          setDuration(Number.isFinite(value) ? value : 0);
        }}
        onVolumeChange={(event) => publishAudio(event.currentTarget)}
      />
      {buffering && !error && <div className="hls-player__loading" role="status">Загрузка видео…</div>}
      {advance && <div key={advance.id} className="hls-player__advance"
        style={{ "--advance-duration": `${AUTO_ADVANCE_DELAY}ms` } as CSSProperties}>
        <p role="status">Следующее видео <strong>{advance.title}</strong></p>
        <button className="hls-player__advance-cancel" type="button" aria-label="Отменить автопереход"
          aria-keyshortcuts="Escape" title="Отменить автопереход" onClick={dismissAdvance}>
          <Icon name="close" />
        </button>
        <div className="hls-player__advance-progress" aria-hidden="true" />
      </div>}
      {needsPlay && !error && <button ref={startRef} className="hls-player__start" type="button"
        aria-label="Воспроизвести видео" onClick={play}>
        <svg aria-hidden="true" width="32" height="32" viewBox="0 0 32 32" fill="currentColor">
          <path d="M11 6.5a1 1 0 0 0-1.5.86v17.28a1 1 0 0 0 1.5.86l14.2-8.64a1 1 0 0 0 0-1.72Z" />
        </svg>
      </button>}
      {error && <div className="hls-player__error">
        <p role="alert">{error}</p>
        <button type="button" onClick={retry}>Повторить</button>
      </div>}
      {!error && <div className="hls-player__controls" data-hidden={playing && !controlsVisible}>
        <input className="hls-player__seek" type="range" min={0} max={duration} step="any"
          value={Math.min(position, duration)} disabled={!duration} aria-label="Позиция воспроизведения"
          style={{ "--range-fill": `${duration ? Math.min(position / duration, 1) * 100 : 0}%` } as CSSProperties}
          aria-valuetext={`${formatTime(position)} из ${formatTime(duration)}`}
          onChange={(event) => {
            if (!videoRef.current) return;
            videoRef.current.currentTime = event.currentTarget.valueAsNumber;
            setPosition(videoRef.current.currentTime);
          }} />
        <div className="hls-player__toolbar">
          <button className="hls-player__control" type="button" aria-label={playLabel} title={playLabel}
            onClick={togglePlayback}><Icon name={playing ? "pause" : "play"} /></button>
          {queueControls && <>
            <button className="hls-player__control" type="button" aria-label="Предыдущее" title="Предыдущее видео"
              disabled={!queueControls.canGoBack} onClick={queueControls.onPrevious}><Icon name="previous" /></button>
            <button className="hls-player__control" type="button" aria-label="Следующее" title="Следующее видео"
              disabled={!queueControls.canGoForward} onClick={queueControls.onNext}><Icon name="next" /></button>
          </>}
          <button className="hls-player__control" type="button" aria-label={muteLabel} title={muteLabel}
            onClick={toggleMute}>
            <Icon name={audio.muted || audio.volume === 0 ? "muted" : "volume"} />
          </button>
          <input className="hls-player__volume" type="range" min={0} max={1} step={0.01} value={volume}
            aria-label="Громкость" aria-valuetext={`${Math.round(volume * 100)}%`}
            style={{ "--range-fill": `${volume * 100}%` } as CSSProperties}
            data-muted={audio.muted}
            onChange={(event) => {
              const video = videoRef.current;
              if (!video) return;
              setPlaybackVolume(video, event.currentTarget.valueAsNumber);
              publishAudio(video);
            }} />
          <span className="hls-player__time">
            {formatTime(position)} <span className="hls-player__time-separator">/</span> {formatTime(duration)}
          </span>
          <PlayerSettings speed={speed} onSpeedChange={(value) => {
            if (videoRef.current) videoRef.current.playbackRate = value;
          }} quality={quality} options={qualityOptions}
            autoplayNext={preferences.autoplay_next} onAutoplayNextChange={changeAutoplayNext}
            onQualityChange={(value) => { if (value !== quality) changeQuality.current?.(value); }} />
          <button className="hls-player__control" type="button" aria-label={fullscreenLabel} title={fullscreenLabel}
            onClick={toggleFullscreen}><Icon name={fullscreen ? "exitFullscreen" : "fullscreen"} /></button>
        </div>
      </div>}
    </div>
  </section>;
}
