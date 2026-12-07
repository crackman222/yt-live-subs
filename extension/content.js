// Runs inside YouTube pages. Reports which video is open and how it's playing.
(() => {
  function videoId() {
    const u = new URL(location.href);
    if (u.pathname === '/watch') return u.searchParams.get('v');
    const m = u.pathname.match(/^\/(live|shorts)\/([\w-]{6,})/);
    if (m) return m[2];
    // Channel live pages (/@name/live, /channel/ID/live) keep that URL; the watch page element knows the id.
    if (/\/live\/?$/.test(u.pathname)) return document.querySelector('ytd-watch-flexy')?.getAttribute('video-id') || null;
    return null;
  }

  function state() {
    const id = videoId();
    const v = document.querySelector('video.html5-main-video') || document.querySelector('video');
    const player = document.querySelector('#movie_player');
    const s = { videoId: id, url: id ? `https://www.youtube.com/watch?v=${id}` : location.href, title: document.title.replace(/ - YouTube$/, '') };
    if (id && v) {
      s.paused = v.paused || v.ended;
      s.currentTime = v.currentTime;
      s.ad = !!(player && player.classList.contains('ad-showing'));
      // For live streams: how far the player is behind the newest audio it could play.
      const behind = document.documentElement.dataset.liveSubsBehind;  // written by page.js
      if (behind) s.behindEdge = +behind;
      s.rate = v.playbackRate;
    }
    return s;
  }

  function report() {
    let s;
    try { s = state(); } catch { return; }
    try { const r = chrome.runtime.sendMessage({ type: 'state', state: s }); if (r && r.catch) r.catch(() => {}); } catch { /* extension reloaded */ }
  }

  setInterval(() => report(), 1000);
  for (const ev of ['play', 'pause', 'seeked', 'loadedmetadata', 'ratechange', 'ended'])
    document.addEventListener(ev, () => report(), true);  // media events don't bubble; capture them
  window.addEventListener('yt-navigate-finish', () => setTimeout(() => report(), 300));
  report();
})();
