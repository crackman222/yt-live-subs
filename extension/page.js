// Runs in the YouTube page itself, where the player's own API is reachable (content.js can't call it).
// The player knows how far you are behind the live edge; <video>.seekable doesn't, on YouTube live.
setInterval(() => {
  const p = document.getElementById('movie_player');
  const s = p && p.getProgressState && p.getProgressState();
  document.documentElement.dataset.liveSubsBehind =
    s && s.seekableEnd != null && s.current != null ? Math.max(0, s.seekableEnd - s.current) : '';
}, 500);
