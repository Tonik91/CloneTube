import type { ReactNode } from "react";

const artwork = {
  menu: <path d="M4 6h16M4 12h16M4 18h16" />,
  brand: <><path d="M4 8.5 17 4v15.5L4 16z" /><path d="m9 10 4 2.2-4 2.2z" /></>,
  appearance: <path d="M20 15a8.5 8.5 0 0 1-11-11A8.5 8.5 0 1 0 20 15Z" />,
  search: <><circle cx="10.75" cy="10.75" r="5.75" /><path d="m15 15 4.5 4.5" /></>,
  home: <path d="m3.5 10 8.5-6.5 8.5 6.5v9a1 1 0 0 1-1 1h-5v-6h-5v6h-5a1 1 0 0 1-1-1z" />,
  videos: <><rect x="3.5" y="5.5" width="17" height="13" rx="2.5" /><path d="m10 9 5 3-5 3z" /></>,
  upload: <path d="M12 16V4m-5 5 5-5 5 5M4 15v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4" />,
  user: <><circle cx="12" cy="8.25" r="3.25" /><path d="M5 20v-1.25A4.75 4.75 0 0 1 9.75 14h4.5A4.75 4.75 0 0 1 19 18.75V20" /></>,
  close: <path d="m6 6 12 12M6 18 18 6" />,
  link: <path d="M9 5h10v10M19 5 7 17" />,
  sun: <><circle cx="12" cy="12" r="4" /><path d="M12 2v2m0 16v2M2 12h2m16 0h2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4m0-14.2-1.4 1.4M6.3 17.7l-1.4 1.4" /></>,
  monitor: <><rect x="3" y="4" width="18" height="13" rx="2" /><path d="M12 17v3m-4 0h8" /></>,
  refresh: <><path d="M20 4v5h-5M4 20v-5h5" /><path d="M4.75 9a7.75 7.75 0 0 1 13-3.2L20 9M4 15l2.25 3.2A7.75 7.75 0 0 0 19.25 15" /></>,
  lock: <><rect x="5.5" y="10" width="13" height="10" rx="2" /><path d="M8.5 10V7a3.5 3.5 0 0 1 7 0v3M12 14.25v1.5" /></>,
  globe: <><circle cx="12" cy="12" r="8" /><ellipse cx="12" cy="12" rx="3.5" ry="8" /><path d="M4 12h16" /></>,
  subscriptions: <><path d="M7 3.5h10M5 6.5h14" /><rect x="3.5" y="9.5" width="17" height="11" rx="2" /><path d="m10.5 12.5 4 2.5-4 2.5z" /></>,
  like: <><path d="M6.5 10h-3v10h3zM6.5 10l4.5-6a1.75 1.75 0 0 1 3 1.6l-1 4.4h5.6a2 2 0 0 1 2 2.35l-1 5.6A2.5 2.5 0 0 1 17.15 20H6.5z" /></>,
  dislike: <g transform="rotate(180 12 12)"><path d="M6.5 10h-3v10h3zM6.5 10l4.5-6a1.75 1.75 0 0 1 3 1.6l-1 4.4h5.6a2 2 0 0 1 2 2.35l-1 5.6A2.5 2.5 0 0 1 17.15 20H6.5z" /></g>,
  more: <><circle cx="6" cy="12" r="1" /><circle cx="12" cy="12" r="1" /><circle cx="18" cy="12" r="1" /></>,
  flag: <path d="M5 21V4m0 1c5-4 9 4 14 0v9c-5 4-9-4-14 0" />,
  shield: <><path d="M12 3 4.5 6v5c0 4.8 3.2 8.3 7.5 10 4.3-1.7 7.5-5.2 7.5-10V6z" /><path d="m9 12 2 2 4-4" /></>,
  playlist: <><path d="M4 6.5h16M4 12h11M4 17.5h8" /><path d="m16 15 4 2.5-4 2.5z" /></>,
  bookmark: <path d="M7 4.5h10a1 1 0 0 1 1 1v14l-6-4-6 4v-14a1 1 0 0 1 1-1z" />,
  plus: <path d="M12 5v14M5 12h14" />,
  play: <path d="m8 5 11 7-11 7z" />,
  pause: <path d="M9 5v14m6-14v14" />,
  previous: <path d="M5 6v12m14-12-9 6 9 6z" />,
  next: <path d="M19 6v12M5 6l9 6-9 6z" />,
  settings: <><circle cx="12" cy="12" r="3" /><path d="M10 3h4l.6 2.4 1.5.9 2.4-.7 2 3.4-1.8 1.8v2.4l1.8 1.8-2 3.4-2.4-.7-1.5.9L14 21h-4l-.6-2.4-1.5-.9-2.4.7-2-3.4 1.8-1.8v-2.4L3.5 9l2-3.4 2.4.7 1.5-.9z" /></>,
  volume: <><path d="M4 9h4l4-4v14l-4-4H4z" /><path d="M15 9a4 4 0 0 1 0 6m2-8a7 7 0 0 1 0 10" /></>,
  muted: <><path d="M4 9h4l4-4v14l-4-4H4z" /><path d="m16 10 4 4m0-4-4 4" /></>,
  fullscreen: <path d="M9 4H4v5m11-5h5v5M4 15v5h5m11-5v5h-5" />,
  exitFullscreen: <path d="M4 9h5V4m11 5h-5V4M9 20v-5H4m11 5v-5h5" />,
  chevronLeft: <path d="m14 6-6 6 6 6" />,
  chevronRight: <path d="m10 6 6 6-6 6" />,
  check: <path d="m5 12 4 4L19 6" />,
  up: <path d="M12 19V5m-5 5 5-5 5 5" />,
  down: <path d="M12 5v14m-5-5 5 5 5-5" />,
} satisfies Record<string, ReactNode>;

export function Icon({ name }: { name: keyof typeof artwork }) {
  return (
    <svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round">
      {artwork[name]}
    </svg>
  );
}
