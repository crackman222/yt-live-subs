// Works in Chrome, Edge (service worker) and Firefox (background script).
// Picks the YouTube tab you're watching and forwards its state to the overlay app on 127.0.0.1.
const OVERLAY = 'http://127.0.0.1:8766/tab';
// Firefox treats host permissions as optional in MV3: without them content.js never runs and fetch is blocked.
const ORIGINS = ['https://www.youtube.com/*', 'http://127.0.0.1/*'];
const states = new Map();           // tabId -> latest state from that tab
const activeByWindow = new Map();   // windowId -> active tabId
let focusedWindow = null;
let chosen = null;                  // tabId we're following

function pick() {
  const ok = id => states.has(id) && states.get(id).videoId;
  // 1. the YouTube tab you're looking at right now
  const front = activeByWindow.get(focusedWindow);
  if (ok(front)) return front;
  // 2. keep following the last one, even if you switched to another tab or app
  if (ok(chosen)) return chosen;
  // 3. any YouTube tab that is playing, otherwise any visible YouTube tab
  for (const [id, s] of states) if (s.videoId && !s.paused) return id;
  for (const id of activeByWindow.values()) if (ok(id)) return id;
  return null;
}

async function send() {
  chosen = pick();
  const body = chosen ? { ...states.get(chosen), tabId: chosen, sentAt: Date.now() } : { videoId: null, sentAt: Date.now() };
  try {
    const r = await fetch(OVERLAY, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const j = await r.json();
    chrome.action.setBadgeText({ text: 'ON' });
    chrome.action.setBadgeBackgroundColor({ color: '#16a34a' });
    chrome.action.setTitle({ title: `Live Subtitles: ${j.status || 'connected'}` });
  } catch {
    chrome.action.setBadgeText({ text: '' });
    chrome.action.setTitle({ title: 'Live Subtitles: overlay not running (start overlay.py)' });
    checkAccess();
  }
}

async function checkAccess() {
  if (await chrome.permissions.contains({ origins: ORIGINS })) return;
  chrome.action.setBadgeText({ text: '!' });
  chrome.action.setBadgeBackgroundColor({ color: '#dc2626' });
  chrome.action.setTitle({ title: 'Live Subtitles: click to allow access to YouTube, then reload the YouTube tab' });
}
// permissions.request must run straight inside the click handler (user gesture), so no await before it.
chrome.action.onClicked.addListener(() => chrome.permissions.request({ origins: ORIGINS }).then(send));
chrome.permissions.onAdded.addListener(() => send());
checkAccess();

chrome.runtime.onMessage.addListener((msg, sender) => {
  if (msg.type !== 'state' || !sender.tab) return;
  states.set(sender.tab.id, msg.state);
  if (sender.tab.active) activeByWindow.set(sender.tab.windowId, sender.tab.id);
  send();
});
chrome.tabs.onActivated.addListener(({ tabId, windowId }) => { activeByWindow.set(windowId, tabId); send(); });
chrome.tabs.onRemoved.addListener(tabId => { states.delete(tabId); send(); });
chrome.tabs.onUpdated.addListener((tabId, info) => {
  if (info.url && !info.url.startsWith('https://www.youtube.com/')) { states.delete(tabId); send(); }
});
chrome.windows.onFocusChanged.addListener(id => { if (id !== chrome.windows.WINDOW_ID_NONE) { focusedWindow = id; send(); } });
chrome.windows.getLastFocused(w => { if (w) focusedWindow = w.id; });
