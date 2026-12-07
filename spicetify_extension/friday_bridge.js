// Friday (Пятница) Spicetify WebSocket Bridge (ws://127.0.0.1:18767)
// Enables background playback, track search, queue, volume, heart, and track info without stealing focus.

(function fridaySpicetifyBridge() {
  const WS_URL = "ws://127.0.0.1:18767";
  let ws = null;
  let reconnectTimer = null;

  function ready() {
    return (
      typeof Spicetify !== "undefined" &&
      Spicetify.Player &&
      Spicetify.Platform &&
      Spicetify.CosmosAsync
    );
  }

  function getNowPlaying() {
    const item = Spicetify.Player.data?.item || null;
    const meta = item?.metadata || {};
    const artists = [];
    if (meta.artist_name) artists.push(meta.artist_name);
    for (let i = 1; i <= 4; i++) {
      const a = meta[`artist_name:${i}`];
      if (a && !artists.includes(a)) artists.push(a);
    }
    const artistText = artists.join(", ");
    const title = meta.title || item?.name || "";
    return {
      is_playing: Boolean(Spicetify.Player.isPlaying()),
      title,
      artist: artistText,
      album: meta.album_title || "",
      uri: item?.uri || "",
      progress_ms: Number(Spicetify.Player.getProgress?.() || 0),
      duration_ms: Number(Spicetify.Player.getDuration?.() || 0),
      volume_percent: Math.round(Number(Spicetify.Player.getVolume?.() || 0) * 100),
      liked: Boolean(Spicetify.Player.getHeart?.()),
      shuffle: Boolean(Spicetify.Player.getShuffle?.()),
    };
  }

  async function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  async function playLiked() {
    try {
      if (Spicetify.Platform?.PlayerAPI?.play) {
        await Spicetify.Platform.PlayerAPI.play(
          { uri: "spotify:collection:tracks" },
          {},
          {}
        );
        await sleep(300);
        return getNowPlaying();
      }
    } catch (_err) {}

    if (Spicetify.Platform?.LibraryAPI?.getTracks) {
      const res = await Spicetify.Platform.LibraryAPI.getTracks({
        limit: 20,
        offset: 0,
      });
      const items = res?.items || [];
      if (items.length > 0 && items[0]?.uri) {
        await Spicetify.Player.playUri(items[0].uri);
        await sleep(300);
        return getNowPlaying();
      }
    }
    throw new Error("Не удалось запустить плейлист «Любимые треки».");
  }

  async function findLocalPlaylistUri(query) {
    const q = (query || "").toLowerCase().trim();
    if (!q || !Spicetify.Platform?.RootlistAPI?.getContents) return null;
    try {
      const root = await Spicetify.Platform.RootlistAPI.getContents({ flatten: true });
      const stack = Array.isArray(root?.items) ? [...root.items] : [];
      while (stack.length > 0) {
        const node = stack.shift();
        if (!node) continue;
        if (node.type === "playlist" && node.name && node.uri) {
          if (node.name.toLowerCase().includes(q)) {
            return { uri: node.uri, name: node.name, kind: "playlist" };
          }
        }
        if (Array.isArray(node.items)) {
          stack.push(...node.items);
        }
      }
    } catch (_err) {}
    return null;
  }

  function formatTrackName(name, artistsArr) {
    const cleanName = String(name || "").trim();
    const artistNames = (Array.isArray(artistsArr) ? artistsArr : [])
      .map((a) => a?.profile?.name || a?.name || "")
      .filter(Boolean);
    if (artistNames.length > 0 && cleanName) {
      return `${artistNames.join(", ")} — ${cleanName}`;
    }
    return cleanName || artistNames.join(", ");
  }

  function extractCandidateFromData(data) {
    if (!data || typeof data !== "object") return null;
    const uri = typeof data.uri === "string" ? data.uri : "";
    const typename = data.__typename || "";
    if (!/^spotify:(track|playlist|album|artist):[A-Za-z0-9]+$/i.test(uri)) {
      return null;
    }
    let kind = "track";
    if (typename === "Playlist" || uri.startsWith("spotify:playlist:")) {
      kind = "playlist";
    } else if (typename === "Album" || uri.startsWith("spotify:album:")) {
      kind = "album";
    } else if (typename === "Artist" || uri.startsWith("spotify:artist:")) {
      kind = "artist";
    }
    let name = data.name || data.profile?.name || "";
    if (kind === "track" || kind === "album") {
      name = formatTrackName(data.name, data.artists?.items || data.artists) || name;
    }
    return { uri, name: name || uri, kind };
  }

  function extractGraphQLCandidates(resp) {
    const out = [];
    const seen = new Set();
    const pushItem = (cand) => {
      if (!cand || !cand.uri || seen.has(cand.uri)) return;
      seen.add(cand.uri);
      out.push(cand);
    };

    const s2 = resp?.data?.searchV2 || resp?.searchV2 || {};
    const lists = [
      s2.topResultsV2?.itemsV2,
      s2.tracksV2?.items,
      s2.playlists?.items,
      s2.albumsV2?.items,
      s2.artists?.items,
    ];
    for (const arr of lists) {
      if (!Array.isArray(arr)) continue;
      for (const entry of arr) {
        const data = entry?.item?.data || entry?.data || entry;
        pushItem(extractCandidateFromData(data));
      }
    }

    if (out.length === 0 && resp && typeof resp === "object") {
      const stack = [resp];
      const visited = new Set();
      let budget = 400;
      while (stack.length > 0 && budget-- > 0) {
        const node = stack.pop();
        if (!node || typeof node !== "object" || visited.has(node)) continue;
        visited.add(node);
        if (typeof node.uri === "string") {
          pushItem(extractCandidateFromData(node));
        }
        const vals = Array.isArray(node) ? node : Object.values(node);
        for (const v of vals) {
          if (v && typeof v === "object") stack.push(v);
        }
      }
    }
    return out;
  }

  function pickBestCandidate(candidates, preferPlaylist) {
    if (!Array.isArray(candidates) || candidates.length === 0) return null;
    const order = preferPlaylist
      ? ["playlist", "album", "track", "artist"]
      : ["track", "playlist", "album", "artist"];
    for (const kind of order) {
      const hit = candidates.find((c) => c && c.kind === kind && c.uri);
      if (hit) return hit;
    }
    return candidates[0];
  }

  async function searchLikedTrack(cleanSearch) {
    const tokens = String(cleanSearch || "")
      .toLowerCase()
      .split(/\s+/)
      .filter((t) => t.length >= 2);
    if (tokens.length === 0 || !Spicetify.Platform?.LibraryAPI?.getTracks) return null;
    try {
      const res = await Spicetify.Platform.LibraryAPI.getTracks({ limit: 150, offset: 0 });
      const items = res?.items || [];
      let best = null;
      let bestScore = 0;
      for (const tr of items) {
        if (!tr?.uri) continue;
        const artists = Array.isArray(tr.artists)
          ? tr.artists.map((a) => a?.name || "").filter(Boolean).join(", ")
          : "";
        const title = String(tr.name || "");
        const hay = `${artists} ${title}`.toLowerCase();
        let hits = 0;
        for (const tok of tokens) {
          if (hay.includes(tok)) hits += 1;
        }
        if (hits === tokens.length && hits > bestScore) {
          bestScore = hits;
          best = {
            uri: tr.uri,
            name: artists ? `${artists} — ${title}` : title,
            kind: "track",
          };
        }
      }
      return best;
    } catch (_err) {
      return null;
    }
  }

  async function playUriSafe(uri) {
    try {
      if (typeof Spicetify.Player?.playUri === "function") {
        await Spicetify.Player.playUri(uri);
        return;
      }
    } catch (_err) {}
    if (Spicetify.Platform?.PlayerAPI?.play) {
      await Spicetify.Platform.PlayerAPI.play({ uri }, {}, {});
      return;
    }
    throw new Error("API воспроизведения Spotify недоступен.");
  }

  async function searchAndPlay(query, addToQueue) {
    const q = (query || "").trim();
    const qLow = q.toLowerCase();
    if (!q) {
      throw new Error("Пустой поисковый запрос.");
    }

    if (
      !addToQueue &&
      /(любим|liked|лайкнут|избранн|мо[ию]\s+трек)/i.test(qLow)
    ) {
      const np = await playLiked();
      return { matched: "Любимые треки", kind: "collection", now_playing: np };
    }

    let picked = null;
    const errors = [];
    const preferPlaylist = /плейлист|playlist|подборк/i.test(qLow);
    const cleanSearch = q.replace(/\b(плейлист|playlist|трек|песню|песня|музыку)\b/gi, "").trim() || q;

    if (preferPlaylist) {
      const localPl = await findLocalPlaylistUri(cleanSearch);
      if (localPl) {
        picked = { ...localPl, strategy: "local_playlist" };
      }
    }

    // Strategy A: Spotify Desktop internal GraphQL searchModalResults
    if (!picked && Spicetify.GraphQL?.Request) {
      try {
        const defModal = Spicetify.GraphQL.Definitions?.searchModalResults || {
          name: "searchModalResults",
          operation: "query",
          sha256Hash: "9a79751378a306d87d9789fa0c4a8f7c7213891c47a3993a0d0b58ff26514e59",
          value: null,
        };
        const resp = await Spicetify.GraphQL.Request(defModal, {
          limit: 10,
          numberOfTopResults: 10,
          offset: 0,
          searchTerm: cleanSearch,
          includeAuthors: false,
        });
        const best = pickBestCandidate(extractGraphQLCandidates(resp), preferPlaylist);
        if (best) {
          picked = { ...best, strategy: "graphql_searchModalResults" };
        }
      } catch (err) {
        errors.push(`searchModalResults: ${err?.message || err}`);
      }
    }

    // Strategy B: Spotify Desktop internal GraphQL searchDesktop
    if (!picked && Spicetify.GraphQL?.Request) {
      try {
        const defDesktop = Spicetify.GraphQL.Definitions?.searchDesktop || {
          name: "searchDesktop",
          operation: "query",
          sha256Hash: "db61238974d27839a136c9dc02bfdbe3fab7635f21cf85976ebff9a1ee281345",
          value: null,
        };
        const resp = await Spicetify.GraphQL.Request(defDesktop, {
          searchTerm: cleanSearch,
          offset: 0,
          limit: 10,
          numberOfTopResults: 5,
          includeAudiobooks: false,
          includePreReleases: false,
          includeAlbumPreReleases: false,
          includeAuthors: false,
          includeEpisodeContentRatingsV2: false,
        });
        const best = pickBestCandidate(extractGraphQLCandidates(resp), preferPlaylist);
        if (best) {
          picked = { ...best, strategy: "graphql_searchDesktop" };
        }
      } catch (err) {
        errors.push(`searchDesktop: ${err?.message || err}`);
      }
    }

    // Strategy C: Legacy CosmosAsync Web API search
    if (!picked) {
      try {
        const resp = await Spicetify.CosmosAsync.get(
          "https://api.spotify.com/v1/search?q=" +
            encodeURIComponent(cleanSearch) +
            "&type=track,artist,playlist&limit=5"
        );
        const tracks = resp?.tracks?.items || [];
        const playlists = resp?.playlists?.items || [];
        const artists = resp?.artists?.items || [];

        if (preferPlaylist && playlists.length > 0) {
          picked = { uri: playlists[0].uri, name: playlists[0].name, kind: "playlist", strategy: "cosmos_v1" };
        } else if (tracks.length > 0) {
          const tr = tracks[0];
          const artistName = tr.artists?.[0]?.name || "";
          picked = {
            uri: tr.uri,
            name: artistName ? `${artistName} — ${tr.name}` : tr.name,
            kind: "track",
            strategy: "cosmos_v1",
          };
        } else if (artists.length > 0) {
          picked = { uri: artists[0].uri, name: artists[0].name, kind: "artist", strategy: "cosmos_v1" };
        } else if (playlists.length > 0) {
          picked = { uri: playlists[0].uri, name: playlists[0].name, kind: "playlist", strategy: "cosmos_v1" };
        }
      } catch (err) {
        errors.push(`cosmos_v1: ${err?.message || err}`);
      }
    }

    // Strategy D: Local library playlists & Liked Songs fallback
    if (!picked) {
      const localPl = await findLocalPlaylistUri(cleanSearch);
      if (localPl) {
        picked = { ...localPl, strategy: "local_playlist" };
      }
    }
    if (!picked) {
      const likedMatch = await searchLikedTrack(cleanSearch);
      if (likedMatch) {
        picked = { ...likedMatch, strategy: "liked_library" };
      }
    }

    if (!picked || !picked.uri) {
      throw new Error(
        `По запросу «${q}» ничего не найдено в Spotify${
          errors.length ? " (" + errors.slice(0, 2).join("; ") + ")" : ""
        }.`
      );
    }

    if (addToQueue) {
      if (typeof Spicetify.addToQueue === "function") {
        await Spicetify.addToQueue([{ uri: picked.uri }]);
      } else if (Spicetify.Platform?.PlayerAPI?.addToQueue) {
        await Spicetify.Platform.PlayerAPI.addToQueue([{ uri: picked.uri }]);
      } else {
        throw new Error("API очереди недоступен в текущей версии Spotify.");
      }
      return {
        status: "queued",
        matched: picked.name,
        uri: picked.uri,
        kind: picked.kind,
        source_strategy: picked.strategy,
      };
    }

    await playUriSafe(picked.uri);
    await sleep(350);
    return {
      status: "ok",
      matched: picked.name,
      uri: picked.uri,
      kind: picked.kind,
      source_strategy: picked.strategy,
      now_playing: getNowPlaying(),
    };
  }

  async function handleCommand(cmd, params) {
    const p = params || {};
    switch (cmd) {
      case "ping":
      case "now_playing":
        return getNowPlaying();
      case "play":
        Spicetify.Player.play();
        return getNowPlaying();
      case "pause":
        Spicetify.Player.pause();
        return getNowPlaying();
      case "toggle":
        Spicetify.Player.togglePlay();
        return getNowPlaying();
      case "next":
        Spicetify.Player.next();
        await sleep(220);
        return getNowPlaying();
      case "prev":
        Spicetify.Player.back();
        await sleep(220);
        return getNowPlaying();
      case "seek": {
        const ms = Math.max(0, Number(p.ms || 0));
        Spicetify.Player.seek(ms);
        return { seek_ms: ms, now_playing: getNowPlaying() };
      }
      case "set_volume": {
        const pct = Math.max(0, Math.min(100, Number(p.percent ?? 50)));
        Spicetify.Player.setVolume(pct / 100);
        return { volume_percent: pct };
      }
      case "like": {
        const desired = p.state;
        const cur = Boolean(Spicetify.Player.getHeart?.());
        if (desired === undefined || desired === null) {
          Spicetify.Player.toggleHeart();
          return { liked: !cur, track: getNowPlaying().title };
        }
        const want = Boolean(desired);
        if (want !== cur) {
          Spicetify.Player.toggleHeart();
        }
        return { liked: want, track: getNowPlaying().title };
      }
      case "shuffle": {
        const cur = Boolean(Spicetify.Player.getShuffle?.());
        const want = p.state === undefined || p.state === null ? !cur : Boolean(p.state);
        Spicetify.Player.setShuffle(want);
        return { shuffle: want };
      }
      case "play_liked":
        return await playLiked();
      case "search_and_play":
        return await searchAndPlay(p.query || "", Boolean(p.add_to_queue));
      case "debug_apis":
        return {
          graphql_request: Boolean(Spicetify.GraphQL?.Request),
          search_defs: Object.keys(Spicetify.GraphQL?.Definitions || {}).filter((k) =>
            /search/i.test(k)
          ),
          platform_keys: Object.keys(Spicetify.Platform || {}),
        };
      default:
        throw new Error(`Неизвестная команда Spicetify: ${cmd}`);
    }
  }

  function scheduleReconnect() {
    if (reconnectTimer) return;
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null;
      connect();
    }, 2500);
  }

  function connect() {
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
      return;
    }
    try {
      ws = new WebSocket(WS_URL);
    } catch (_err) {
      scheduleReconnect();
      return;
    }

    ws.onmessage = async (event) => {
      let msg;
      try {
        msg = JSON.parse(event.data);
      } catch (_err) {
        return;
      }
      const id = msg?.id;
      const cmd = msg?.cmd;
      if (!id || !cmd) return;
      try {
        const data = await handleCommand(cmd, msg.params);
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ id, ok: true, data }));
        }
      } catch (err) {
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ id, ok: false, error: String(err?.message || err) }));
        }
      }
    };

    ws.onclose = () => {
      ws = null;
      scheduleReconnect();
    };

    ws.onerror = () => {
      try {
        ws?.close();
      } catch (_err) {}
    };
  }

  function boot() {
    if (!ready()) {
      setTimeout(boot, 500);
      return;
    }
    connect();
  }

  boot();
})();
