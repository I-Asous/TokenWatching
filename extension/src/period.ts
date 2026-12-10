export type Range = "day" | "week" | "month";

// The period a range and offset cover: offset 0 is the current day, week (from Sunday) or month, -1 the one before
export function periodBounds(range: Range, offset: number, now = new Date()): { start: Date; end: Date } {
  const start = new Date(now);
  start.setHours(0, 0, 0, 0);
  if (range === "day") start.setDate(start.getDate() + offset);
  else if (range === "week") start.setDate(start.getDate() - start.getDay() + offset * 7);
  else { start.setDate(1); start.setMonth(start.getMonth() + offset); }
  const end = new Date(start);
  if (range === "day") end.setDate(end.getDate() + 1);
  else if (range === "week") end.setDate(end.getDate() + 7);
  else end.setMonth(end.getMonth() + 1);
  return { start, end };
}
