import { useEffect, useId, useRef } from "react";
import type { PointerEvent, ReactNode, MouseEvent } from "react";
import type { Channel, VideoCard } from "./api";
import { CatalogCard } from "./VideoPages";

type Drag = { pointer: number; button: number; x: number; y: number; scroll: number; active: boolean };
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
    element.addEventListener("wheel", scrollWheel, { passive: false });
    return () => element.removeEventListener("wheel", scrollWheel);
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
    // Capture on the pressed element so a regular click still activates its link.
    (event.target as Element).setPointerCapture(event.pointerId);
    drag.current = { pointer: event.pointerId, button: event.button, x: event.clientX, y: event.clientY,
      scroll: element.scrollLeft, active: false };
  }

  function finish(event: PointerEvent<HTMLUListElement>) {
    if (drag.current?.pointer !== event.pointerId) return;
    drag.current = undefined;
    event.currentTarget.removeAttribute("data-dragging");
  }

  function move(event: PointerEvent<HTMLUListElement>) {
    const state = drag.current;
    if (!state || state.pointer !== event.pointerId) return;
    if (!(event.buttons & (state.button === 1 ? 4 : 1))) {
      finish(event);
      return;
    }
    const distance = event.clientX - state.x;
    if (!state.active) {
      if (Math.abs(event.clientY - state.y) >= dragThreshold && Math.abs(event.clientY - state.y) > Math.abs(distance)) {
        suppressClick.current = true;
        finish(event);
        return;
      }
      if (Math.abs(distance) < dragThreshold) return;
      state.active = true;
      suppressClick.current = true;
      event.currentTarget.dataset.dragging = "";
    }
    event.currentTarget.scrollTo({ left: state.scroll - distance, behavior: "instant" });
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
      onPointerDown={start} onPointerMove={move} onPointerUp={finish} onPointerCancel={finish} onLostPointerCapture={finish}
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
