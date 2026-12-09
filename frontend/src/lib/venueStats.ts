import type { Venue } from "../types";

export interface FieldGroup {
  field: string;
  label: string;
  full: string;
  order: number;
  total: number;
}

export interface VenueStats {
  total: number;
  core: number;
  localPdf: number;
  recommended: number;
}

export function computeVenueStats(venues: Venue[]): VenueStats {
  return venues.reduce(
    (acc, venue) => ({
      total: acc.total + venue.total,
      core: acc.core + venue.core,
      localPdf: acc.localPdf + venue.local_pdf,
      recommended: acc.recommended + venue.recommended,
    }),
    { total: 0, core: 0, localPdf: 0, recommended: 0 },
  );
}

export function computeFieldGroups(venues: Venue[]): FieldGroup[] {
  const groups = new Map<string, FieldGroup>();
  for (const venue of venues) {
    const key = venue.field || "other";
    const existing = groups.get(key);
    if (existing) {
      existing.total += venue.total;
      continue;
    }
    groups.set(key, {
      field: key,
      label: venue.field_label || key,
      full: venue.field_full || venue.field_label || key,
      order: venue.field_order ?? 999,
      total: venue.total,
    });
  }
  return [...groups.values()]
    .filter((group) => group.total > 0)
    .sort((left, right) => left.order - right.order);
}
