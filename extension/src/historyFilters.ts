export type HistoryFilterType = "all" | "audits" | "optimizations";

export type HistoryFilters = {
  type: HistoryFilterType;
  from: string;
  to: string;
};

type FilterableHistoryEntry = { kind: "prompt" | "audit"; createdAt: string };

// Date inputs describe local calendar days; parsing YYYY-MM-DD with Date.parse
// would instead use UTC and shift the boundary in many time zones.
function localDay(value: string): Date | null {
  const parts = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!parts) return null;
  const year = Number(parts[1]);
  const month = Number(parts[2]);
  const day = Number(parts[3]);
  const date = new Date(0);
  date.setFullYear(year, month - 1, day);
  date.setHours(0, 0, 0, 0);
  return date.getFullYear() === year && date.getMonth() === month - 1 && date.getDate() === day ? date : null;
}

export function filterHistoryEntries<T extends FilterableHistoryEntry>(
  entries: readonly T[], filters: HistoryFilters,
): { entries: T[]; error: string | null } {
  const from = filters.from ? localDay(filters.from) : null;
  const to = filters.to ? localDay(filters.to) : null;
  if (filters.from && !from) return { entries: [], error: "Enter a valid From date." };
  if (filters.to && !to) return { entries: [], error: "Enter a valid To date." };
  if (from && to && from.getTime() > to.getTime()) {
    return { entries: [], error: "From date must be on or before To date." };
  }

  // Advancing the calendar day also handles 23- and 25-hour DST days.
  const end = to ? new Date(to) : null;
  end?.setDate(end.getDate() + 1);
  return {
    entries: entries.filter((entry) => {
      if (filters.type === "audits" && entry.kind !== "audit") return false;
      // Pipeline records count as optimization attempts, even if the original was kept.
      if (filters.type === "optimizations" && entry.kind !== "prompt") return false;
      if (!from && !end) return true;
      const timestamp = Date.parse(entry.createdAt);
      return Number.isFinite(timestamp)
        && (!from || timestamp >= from.getTime())
        && (!end || timestamp < end.getTime());
    }),
    error: null,
  };
}
