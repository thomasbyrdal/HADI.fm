/** In-memory artwork URL cache so grid re-renders reuse warm browser loads. */

const ready = new Map<string, string>();
const inflight = new Map<string, Promise<string>>();

/** Return a cached artwork URL if it has already loaded successfully. */
export function peekArtwork(url: string): string | null {
  return ready.get(url) ?? null;
}

/**
 * Load an artwork URL into the browser cache.
 * @param url Absolute artwork URL.
 * @returns Resolves to the same URL once the image has loaded.
 */
export function loadArtwork(url: string): Promise<string> {
  const cached = ready.get(url);
  if (cached) {
    return Promise.resolve(cached);
  }
  const pending = inflight.get(url);
  if (pending) {
    return pending;
  }

  const task = new Promise<string>((resolve, reject) => {
    const img = new Image();
    img.decoding = "async";
    img.onload = () => {
      ready.set(url, url);
      inflight.delete(url);
      resolve(url);
    };
    img.onerror = () => {
      inflight.delete(url);
      reject(new Error(`Failed to load artwork: ${url}`));
    };
    img.src = url;
  });

  inflight.set(url, task);
  return task;
}

/**
 * Start loading artwork URLs without awaiting them.
 * @param urls Artwork URLs; falsy values are ignored.
 */
export function prefetchArtwork(urls: Iterable<string | null | undefined>): void {
  const seen = new Set<string>();
  for (const raw of urls) {
    if (!raw || seen.has(raw) || ready.has(raw) || inflight.has(raw)) {
      continue;
    }
    seen.add(raw);
    void loadArtwork(raw).catch(() => {
      // Keep placeholders for failed URLs; caller hydrates what succeeds.
    });
  }
}

/** Clear the in-memory artwork cache (used by unit tests). */
export function clearArtworkCache(): void {
  ready.clear();
  inflight.clear();
}
