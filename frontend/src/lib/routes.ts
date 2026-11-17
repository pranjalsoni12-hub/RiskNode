// The static export has one page per screen, so IDs travel as query parameters, not path segments.

export function matterHref(id: string, tab?: string): string {
  return `/matters?id=${encodeURIComponent(id)}${tab ? `&tab=${encodeURIComponent(tab)}` : ""}`;
}

export function reportHref(id: string, format?: string): string {
  return `/reports?id=${encodeURIComponent(id)}${format ? `&format=${encodeURIComponent(format)}` : ""}`;
}
