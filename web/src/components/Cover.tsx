import { placeholderSvg, svgUrl } from "../art";
import type { Album } from "../types";

/** The album's cover, or generated artwork when it has none. */
export function Cover({ album, className = "cover" }: { album: Album; className?: string }) {
  const src = album.cover ?? svgUrl(placeholderSvg(album.id, album.artSeed));
  return <img className={className} src={src} alt="" draggable={false} />;
}
