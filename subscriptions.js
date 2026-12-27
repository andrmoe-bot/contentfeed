const listEl = document.getElementById("list");
const filterEl = document.getElementById("filter");
const sortEl = document.getElementById("sort");
let subs = [];
let folders = [];  // every folder's name, in feeds.txt order, including empty ones
let pollTimer;

// The list of subscriptions, and with paused (see showPaused), whether the daily limit is paused.
function show(list, folderList = folders, paused = undefined) {
  subs = list;
  folders = folderList || [];
  render();
  if (paused !== undefined) showPaused(paused, load);
  // While a check is running, look again shortly so its result appears.
  if (subs.some((s) => s.checking || s.older === "loading" || refreshing(s))) schedulePoll();
  else clearTimeout(pollTimer);
}

function schedulePoll() {
  clearTimeout(pollTimer);
  pollTimer = setTimeout(() => load(true), 2000);
}

async function load(background = false) {
  const { data } = await api("/api/subscriptions");
  // Replacing a focused native select closes its picker. Retry even if the check has finished.
  if (background && document.activeElement?.matches("#list .folder-edit select")) {
    schedulePoll();
    return;
  }
  show(data.subscriptions || [], data.folders || [], data.paused ?? null);
}

function sorted(list) {
  const by = {
    file: () => 0,
    name: (a, b) => a.title.localeCompare(b.title),
    latest: (a, b) => (b.latest || 0) - (a.latest || 0),
    problems: (a, b) => !!b.error - !!a.error,
  }[sortEl.value];
  return [...list].sort(by);
}

function render() {
  const q = filterEl.value.trim().toLowerCase();
  const shown = sorted(subs).filter((s) => !q || [s.title, s.url, s.feed_url || "", s.folder || ""].some((v) => v.toLowerCase().includes(q)));
  const failing = subs.filter((s) => s.error).length;
  document.title = `Subscriptions (${subs.length})`;
  document.querySelector("h1").textContent = `Subscriptions (${subs.length})` + (failing ? ` · ${failing} failing` : "");
  if (!subs.length && !folders.length) {
    listEl.replaceChildren(el("div", { class: "empty" }, "No subscriptions yet. Paste a feed or channel above."));
  } else if (!folders.length) {
    // Without folders, the list is as it always was.
    listEl.replaceChildren(shown.length ? el("div", { class: "folder-items" }, ...shown.map(row))
      : el("div", { class: "empty" }, "No subscriptions match that filter."));
  } else {
    // A section for each folder, empty ones too, then the subscriptions in none. While searching,
    // only folders with a match are shown, and empty ones whose name matches.
    const sections = [...folders.map((f) => [f, shown.filter((s) => s.folder === f)]),
      [null, shown.filter((s) => !s.folder || !folders.includes(s.folder))]]
      .filter(([f, list]) => list.length || (f !== null && (!q || f.toLowerCase().includes(q))));
    listEl.replaceChildren(...(sections.length ? sections.map(([f, list]) => folderSection(f, list, q))
      : [el("div", { class: "empty" }, "No subscriptions match that filter.")]));
  }
}

// Which folders you've opened, kept in this browser; "" is No folder. Folders start closed.
const OPENED_KEY = "subscriptions.opened";
function opened() {
  try {
    return new Set(JSON.parse(localStorage.getItem(OPENED_KEY)) || []);
  } catch {
    return new Set();
  }
}

function setOpened(key, isOpen) {
  const keys = opened();
  if (isOpen) keys.add(key); else keys.delete(key);
  try { localStorage.setItem(OPENED_KEY, JSON.stringify([...keys])); } catch { /* private browsing */ }
}

function folderSection(folder, list, q) {
  const key = folder ?? "";
  const count = `${list.length}${q ? " matching" : ""}`;
  const summary = el("summary", {},
    el("span", { class: "folder-name" }, folder ?? "No folder"),
    el("span", { class: "folder-count" }, count));
  if (folder !== null) {
    const rename = el("button", { type: "button", title: `Rename ${folder}` }, "Rename");
    const remove = el("button", { type: "button", class: "danger", title: `Delete ${folder}` }, "Delete");
    // Buttons inside the summary mustn't also fold it up.
    rename.addEventListener("click", (e) => { e.preventDefault(); renameFolder(folder); });
    remove.addEventListener("click", (e) => { e.preventDefault(); removeFolder(folder); });
    summary.append(el("span", { class: "folder-actions" }, rename, remove));
  }
  const details = el("details", { class: "folder" }, summary,
    list.length ? el("div", { class: "folder-items" }, ...list.map(row))
      : el("div", { class: "folder-empty" }, "Nothing in this folder yet. Choose it in a subscription's Folder menu to move it here."));
  // While searching, every folder with a match is open, and that isn't remembered.
  details.open = Boolean(q) || opened().has(key);
  details.addEventListener("toggle", () => { if (!q) setOpened(key, details.open); });
  return details;
}

async function folderAction(body, done) {
  const { ok, data } = await api("/api/folders", body);
  say(ok ? done : `Couldn't change the folder: ${data.error || "unknown error"}`, !ok);
  if (data.subscriptions) show(data.subscriptions, data.folders, data.paused);
  return ok;
}

async function renameFolder(folder) {
  const to = (prompt(`Rename the folder ${folder} to:`, folder) || "").trim();
  if (!to || to === folder) return;
  if (await folderAction({ rename: folder, to }, `Renamed ${folder} to ${to}.`) && opened().has(folder)) {
    setOpened(folder, false);
    setOpened(to, true);
    render();
  }
}

function removeFolder(folder) {
  const n = subs.filter((s) => s.folder === folder).length;
  const what = n ? `Its ${n} subscription${n === 1 ? "" : "s"} will stay, in no folder.` : "It's empty.";
  if (!confirm(`Delete the folder ${folder}? ${what}`)) return;
  folderAction({ remove: folder }, `Deleted the folder ${folder}.`);
}

document.getElementById("new-folder").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = document.getElementById("folder-name");
  const name = input.value.trim();
  if (await folderAction({ add: name }, `Made the folder ${name}.`)) input.value = "";
});

function row(s) {
  const icon = s.icon ? el("img", { src: s.icon, alt: "" }) : null;
  if (icon) icon.onerror = () => icon.remove();

  const statsEl = el("div", { class: "stats" });
  if (s.checking) {
    statsEl.textContent = "Checking…";
  } else if (s.fetched) {
    const parts = [
      `${s.posts} post${s.posts === 1 ? "" : "s"}`,
      s.next_up ? el("a", { href: `/subscription?url=${encodeURIComponent(s.url)}&view=next-up` }, `${s.next_up} next up`) : null,
      s.missing_details ? el("a", { href: `/subscription?url=${encodeURIComponent(s.url)}#missing-details`,
        title: "Without a length, an exact date or a media type, so left out of the main feed" }, `${s.missing_details} missing details`) : null,
      s.latest ? `latest ${ago(s.latest)}` : null,
      `checked ${ago(s.fetched)}`,
      s.older === "loading" ? "loading older videos…" : null,
    ].filter(Boolean);
    parts.forEach((p, i) => {
      if (i > 0) statsEl.append(" · ");
      statsEl.append(p);
    });
  } else {
    statsEl.textContent = "Not checked yet";
  }

  const addr = el("div", { class: "addr" }, el("a", { href: s.href || s.url, target: "_blank", rel: "noopener noreferrer" }, s.url));
  if (s.source === "list") {
    addr.append(el("br"), "An uploaded list of links; upload a file with the same name to replace it");
  } else if (s.page) {
    addr.append(el("br"), "No feed; posts are read from the page");
  } else if (s.feed_url && s.feed_url !== s.url) {
    addr.append(el("br"), "Feed: ", el("a", { href: s.feed_url, target: "_blank", rel: "noopener noreferrer" }, s.feed_url));
  }

  const { folderForm, tagForm, actions, refreshStatus } = subscriptionControls(s, show, undefined, folders);

  return el("section", { class: s.error ? "sub failed" : "sub" },
    el("div", { class: "title" }, icon, el("a", { href: `/subscription?url=${encodeURIComponent(s.url)}` }, s.title)),
    addr,
    statsEl,
    mediaTypeDetails(s),
    s.error ? el("div", { class: "error" }, `Last check failed: ${s.error}`) : null,
    s.older_error ? el("div", { class: "error" }, `${s.older_error[0].toUpperCase()}${s.older_error.slice(1)}; trying again later.`) : null,
    folderForm,
    tagForm,
    actions,
    refreshStatus,
  );
}

document.getElementById("add").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = document.getElementById("url");
  const button = e.submitter;
  const subscribing = button?.value !== "link";
  if (button) button.disabled = true;
  say(subscribing ? "Checking subscription…" : "Adding link…");
  const { ok, data } = await api(subscribing ? "/api/subscriptions" : "/api/links", { url: input.value });
  if (button) button.disabled = false;
  if (ok) {
    input.value = "";
    say(subscribing ? "Subscribed." : "Added to links.txt.");
  } else {
    say(subscribing ? `Couldn't subscribe: ${data.error || "unknown error"}`
      : "Couldn't add that link (invalid or already in the feed).", true);
  }
  if (subscribing) load();
});

// Subscribe to files of links, one at a time, each kept under its own name (see linklists.py).
const uploadInput = document.getElementById("upload-file");
document.getElementById("upload").addEventListener("click", () => uploadInput.click());
uploadInput.addEventListener("change", async () => {
  const files = [...uploadInput.files];
  uploadInput.value = "";
  const done = [], failed = [];
  for (const [i, file] of files.entries()) {
    say(`Uploading ${file.name}${files.length > 1 ? ` (${i + 1} of ${files.length})` : ""}…`);
    const res = await fetch(`/api/lists?name=${encodeURIComponent(file.name)}`, { method: "POST", body: file }).catch(() => null);
    const data = res ? await res.json().catch(() => ({})) : { error: "the server didn't answer" };
    if (res?.ok) done.push(file.name); else failed.push(`${file.name}: ${data.error || "unknown error"}`);
    if (data.subscriptions) show(data.subscriptions, data.folders, data.paused);
  }
  say([done.length ? `Subscribed to ${done.join(", ")}.` : "", ...failed.map((f) => `Couldn't upload ${f}`)]
    .filter(Boolean).join(" "), failed.length > 0);
});

document.getElementById("refresh").addEventListener("click", async (e) => {
  e.target.disabled = true;
  const { ok, data } = await api("/api/refresh", {});
  e.target.disabled = false;
  say(ok ? "Checking every link and subscription in the background; new posts show up as they arrive."
    : `Couldn't refresh: ${data.error || "unknown error"}`, !ok);
  load();
});

filterEl.addEventListener("input", render);
sortEl.addEventListener("change", render);
load();
