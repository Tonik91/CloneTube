import { useEffect, useId, useRef } from "react";
import type { PointerEvent, ReactNode, MouseEvent } from "react";
import type { Channel, VideoCard } from "./api";
import { CatalogCard } from "./VideoPages";

type Drag = { pointer: number; button: number; x: number; y: number; active: boolean };
const dragThreshold = 6;

export function VideoCarousel({ heading, action, videos, channel }: {
  heading: ReactNode;
  action?: ReactNode;
  videos: VideoCard[];
  channel?: Channel;
}) {
  const headingId = useId();
  const track = useRef<HTMLUListElement>(null);
  const drag = useRef<Drag | undefined>(undefined);
  const suppressClick = useRef(false);

  useEffect(() => {
    const element = track.current;
    if (!element) return;
    function scrollWheel(event: WheelEvent) {
      if (!element || event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey ||
        Math.abs(event.deltaX) >= Math.abs(event.deltaY)) return;
      const end = element.scrollWidth - element.clientWidth;
      if (end <= 0) return;
      const distance = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? element.clientWidth : 1);
      // Keep wheel input in the overflowing track when a gesture reaches either edge.
      event.preventDefault();
      element.scrollBy({ left: distance, behavior: "instant" });
    }
    function finish() {
      drag.current = undefined;
      element?.removeAttribute("data-mouse-down");
      element?.removeAttribute("data-dragging");
    }

    function move(event: globalThis.PointerEvent) {
      const state = drag.current;
      if (!element || state?.pointer !== event.pointerId) return;
      if (!(event.buttons & (state.button === 1 ? 4 : 1))) {
        finish();
        return;
      }
      const distance = event.clientX - state.x;
      if (!state.active) {
        const vertical = Math.abs(event.clientY - state.y);
        if (vertical >= dragThreshold && vertical > Math.abs(distance)) {
          suppressClick.current = true;
          finish();
          return;
        }
        if (Math.abs(distance) < dragThreshold) return;
        state.active = true;
        suppressClick.current = true;
        element.dataset.dragging = "";
        // Keep capture on the track, even if a card or its image is replaced.
        element.setPointerCapture(event.pointerId);
      }
      event.preventDefault();
      // Use the last pointer position so reversal works immediately at either scroll boundary.
      element.scrollBy({ left: -distance, behavior: "instant" });
      state.x = event.clientX;
    }

    function end(event: globalThis.PointerEvent) {
      if (drag.current?.pointer === event.pointerId) finish();
    }

    element.addEventListener("wheel", scrollWheel, { passive: false });
    element.addEventListener("lostpointercapture", end);
    window.addEventListener("pointermove", move, { passive: false });
    window.addEventListener("pointerup", end);
    window.addEventListener("pointercancel", end);
    window.addEventListener("blur", finish);
    return () => {
      element.removeEventListener("wheel", scrollWheel);
      element.removeEventListener("lostpointercapture", end);
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", end);
      window.removeEventListener("pointercancel", end);
      window.removeEventListener("blur", finish);
      finish();
    };
  }, []);

  function start(event: PointerEvent<HTMLUListElement>) {
    suppressClick.current = false;
    const element = event.currentTarget;
    if (event.pointerType !== "mouse" || (event.button !== 0 && event.button !== 1) ||
      element.scrollWidth <= element.clientWidth) return;
    const bounds = element.getBoundingClientRect();
    // Let the browser handle its own scrollbar.
    if (event.clientY >= bounds.top + element.clientTop + element.clientHeight) return;
    if (event.button === 1) event.preventDefault();
    element.dataset.mouseDown = "";
    drag.current = { pointer: event.pointerId, button: event.button, x: event.clientX, y: event.clientY, active: false };
  }

  function stopDragClick(event: MouseEvent<HTMLUListElement>) {
    if (!suppressClick.current || event.detail === 0) return;
    event.preventDefault();
    event.stopPropagation();
  }

  return <section className="video-carousel" aria-labelledby={headingId}>
    <header className="video-carousel-header">
      <h2 id={headingId}>{heading}</h2>
      {action}
    </header>
    <ul ref={track} className="video-carousel-track" aria-labelledby={headingId}
      onPointerDown={start}
      onMouseDown={(event) => {
        if (event.button === 1 && drag.current) event.preventDefault();
      }}
      onDragStart={(event) => event.preventDefault()}
      onClickCapture={stopDragClick} onAuxClickCapture={stopDragClick}
      tabIndex={0} onKeyDown={(event) => {
        if (event.target !== event.currentTarget || (event.key !== "ArrowLeft" && event.key !== "ArrowRight")) return;
        event.preventDefault();
        const track = event.currentTarget;
        track.scrollBy({ left: (event.key === "ArrowLeft" ? -1 : 1) * track.clientWidth * .85 });
      }}>
      {videos.map((video) => <CatalogCard key={video.id} video={video} channel={channel} />)}
    </ul>
  </section>;
}
