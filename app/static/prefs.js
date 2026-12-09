// What the person chose in the page (keys, panels, layout, the options of the scanner), kept by the server in
// editor.json of the scans folder. The page's own storage would not do: the application serves the page from another
// port at every start, and the browser keeps its storage per address.
let data = {};
try {
  const r = await fetch("/api/prefs");
  if (r.ok) data = await r.json();
} catch (e) { /* no server answer: the defaults */ }

let queue = Promise.resolve();
const write = () => {
  const body = JSON.stringify(data);
  queue = queue.then(() => fetch("/api/prefs", { method: "PUT", body, keepalive: true })).catch(() => {});
  return queue;
};

export const pref = (key, fallback) => (key in data ? data[key] : fallback);
export function setPref(key, value) {
  data[key] = value;
  return write();
}
export function resetPrefs() {
  data = {};
  return write();
}
