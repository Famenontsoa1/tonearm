import { useEffect, useState } from "react";
import { loadLibrary, type LoadResult } from "./api";
import { JobBar } from "./components/JobBar";
import { Sidebar } from "./components/Sidebar";
import { AlbumPage } from "./pages/AlbumPage";
import { AlbumsPage } from "./pages/AlbumsPage";

/** Hash routes (#/, #/album/<id>) so the Python server only has to serve one page. */
function useRoute(): [string, (p: string) => void] {
  const read = () => window.location.hash.replace(/^#/, "") || "/";
  const [route, setRoute] = useState(read);
  useEffect(() => {
    const on = () => setRoute(read());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return [route, (p) => { window.location.hash = p; }];
}

export default function App() {
  const [data, setData] = useState<LoadResult | null>(null);
  const [query, setQuery] = useState("");
  const [recent, setRecent] = useState<string[]>([]);
  const [route, go] = useRoute();
  useEffect(() => { loadLibrary().then(setData); }, []);

  const albumId = route.startsWith("/album/") ? decodeURIComponent(route.slice(7)) : null;
  const album = albumId && data ? data.library.albums.find((a) => a.id === albumId) : undefined;
  useEffect(() => {
    if (album) setRecent((r) => [album.id, ...r.filter((x) => x !== album.id)].slice(0, 3));
  }, [album]);
  useEffect(() => { document.querySelector(".main")?.scrollTo(0, 0); }, [route]);

  if (!data) return null;
  const { library } = data;
  const current = albumId ? "" : route === "/" ? "albums" : route.slice(1);
  const recentAlbums = recent.map((id) => library.albums.find((a) => a.id === id)).filter((a) => a !== undefined);

  let page;
  if (albumId) {
    page = album ? <AlbumPage album={album} onBack={() => go("/")} />
      : <div className="page"><h1 className="h1">Album not found</h1><p className="muted">It may have been removed from Tonearm.</p></div>;
  } else if (current === "albums") {
    page = <AlbumsPage library={library} query={query} onOpen={(a) => go(`/album/${a.id}`)} />;
  } else {
    page = <div className="page"><h1 className="h1">Not built yet</h1><p className="muted">This page comes after the Albums pages.</p></div>;
  }

  return (
    <div className="window">
      <Sidebar library={library} current={current} recent={recentAlbums} query={query}
        onQuery={(q) => { setQuery(q); if (albumId) go("/"); }} onNavigate={go} />
      <main className="panel main">{page}</main>
      <JobBar job={data.job} />
    </div>
  );
}
