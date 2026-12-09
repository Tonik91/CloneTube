import { useState } from "react";
import { Icon } from "./Icon";

const dateFormat = new Intl.DateTimeFormat("ru-RU", { dateStyle: "medium" });
const numberFormat = new Intl.NumberFormat("ru-RU");

export function VideoDate({ date }: { date: string }) {
  return <time dateTime={date}>{dateFormat.format(new Date(date))}</time>;
}

export function countLabel(count: number | bigint, forms: [string, string, string]) {
  const tens = typeof count === "bigint" ? Number(count % 100n) : count % 100;
  const units = tens % 10;
  const index = tens >= 11 && tens <= 14 ? 2 : units === 1 ? 0 : units >= 2 && units <= 4 ? 1 : 2;
  return `${numberFormat.format(count)} ${forms[index]}`;
}

export function VideoViews({ count }: { count: string }) {
  return <span className="video-views">{countLabel(BigInt(count), ["просмотр", "просмотра", "просмотров"])}</span>;
}

export function Avatar({ source, name }: { source?: string | null; name: string }) {
  const [failed, setFailed] = useState<string>();
  return <span className="avatar" aria-hidden="true">
    {source && source !== failed
      ? <img src={source} alt="" loading="lazy" onError={() => setFailed(source)} />
      : name.slice(0, 1).toLocaleUpperCase()}
  </span>;
}

export function durationLabel(milliseconds: number) {
  const totalSeconds = Math.ceil(milliseconds / 1000);
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor(totalSeconds / 60) % 60;
  const seconds = String(totalSeconds % 60).padStart(2, "0");
  return hours ? `${hours}:${String(minutes).padStart(2, "0")}:${seconds}` : `${minutes}:${seconds}`;
}

export function Thumbnail({ source, duration }: { source?: string; duration?: number }) {
  const [failedSource, setFailedSource] = useState<string>();
  return <span className="thumbnail" aria-hidden="true">
    {source && source !== failedSource
      ? <img src={source} alt="" loading="lazy" onError={() => setFailedSource(source)} />
      : <Icon name="videos" />}
    {duration !== undefined && <span className="duration">{durationLabel(duration)}</span>}
  </span>;
}
