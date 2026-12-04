export type SurfacePress = {
  pointerType: string;
  time: number;
  x: number;
  y: number;
  detail: number;
};

export function surfacePressDelay(pointerType: string) {
  return pointerType === "touch" ? 320 : 500;
}

export function isDoubleSurfacePress(first: SurfacePress, second: SurfacePress) {
  if (first.pointerType !== second.pointerType || second.time - first.time > surfacePressDelay(first.pointerType)) {
    return false;
  }
  const touch = first.pointerType === "touch";
  if (!touch && second.detail < 2) return false;
  return Math.hypot(second.x - first.x, second.y - first.y) <= (touch ? 28 : 8);
}
