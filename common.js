// Shared by index.html and subscriptions.html

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else node.setAttribute(k, v);
  }
  for (const c of children) if (c != null) node.append(c);
  return node;
}

function ago(unix) {
  const s = Date.now() / 1000 - unix;
  if (s < 60) return "just now";
  for (const [unit, secs] of [["year", 31536000], ["month", 2592000], ["week", 604800], ["day", 86400], ["hour", 3600], ["minute", 60]]) {
    const n = Math.floor(s / secs);
    if (n >= 1) return `${n} ${unit}${n > 1 ? "s" : ""} ago`;
  }
}

// Such as "09:30", for a unix time.
function clock(unix) {
  const d = new Date(unix * 1000);
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

// A time with its day, when that isn't today: "14:30", "midnight" (the end of today), "tomorrow
// 09:00", "Mon 09:00" within the week, else "Mon, Nov 30 09:00".
function when(unix) {
  const d = new Date(unix * 1000), today = new Date();
  const days = Math.round((new Date(d).setHours(0, 0, 0, 0) - new Date(today).setHours(0, 0, 0, 0)) / 86400000);
  if (days === 0) return clock(unix);
  if (days === 1 && d.getHours() === 0 && d.getMinutes() === 0) return "midnight";
  if (days === 1) return `tomorrow ${clock(unix)}`;
  const opts = days > 1 && days < 7 ? { weekday: "short" } : { weekday: "short", day: "numeric", month: "short" };
  return `${d.toLocaleDateString(undefined, opts)} ${clock(unix)}`;
}

// GET path, or with a body, POST it as JSON. Returns { ok, data }; a server that doesn't answer is an error too.
async function api(path, body) {
  const res = await fetch(path, body ? {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  } : undefined).catch(() => null);
  if (!res) return { ok: false, data: { error: "the server didn't answer" } };
  const data = await res.json().catch(() => ({}));
  return { ok: res.ok, data };
}

const messageEl = document.getElementById("message");

function say(text, isError = false) {
  messageEl.textContent = text;
  messageEl.className = isError ? "error" : "";
}

const AGE_UNITS = { days: 86400, weeks: 7 * 86400, months: 30 * 86400, years: 365 * 86400 };

const NEW_FOLDER = "\u0000new";

// A subscription's controls, shared by the Subscriptions page and a subscription's own page: move it to
// another folder (of folders, the names of all of them), check it now, tag its old posts
// "don't show again" and unsubscribe. onUpdate gets the new list of subscriptions and the folders after
// each change; onRemoved is called instead after unsubscribing, if given.
function subscriptionControls(s, onUpdate, onRemoved, folders = []) {
  // Folder: moved as soon as you choose one. "New folder…" asks for its name.
  const folderSelect = el("select", { "aria-label": `Folder for ${s.title}` },
    el("option", { value: "" }, "No folder"),
    ...folders.map((f) => el("option", { value: f }, f)),
    el("option", { value: NEW_FOLDER }, "New folder…"));
  folderSelect.value = s.folder || "";
  folderSelect.addEventListener("change", async () => {
    let folder = folderSelect.value;
    if (folder === NEW_FOLDER) {
      folder = (prompt(`Name of the new folder for ${s.title}:`) || "").trim();
      if (!folder) {
        folderSelect.value = s.folder || "";
        return;
      }
    }
    folderSelect.disabled = true;
    const { ok, data } = await api("/api/subscriptions/folder", { url: s.url, folder });
    folderSelect.disabled = false;
    say(ok ? (folder ? `Moved ${s.title} to ${folder}.` : `Moved ${s.title} out of ${s.folder}.`)
      : `Couldn't move ${s.title}: ${data.error || "unknown error"}`, !ok);
    if (!ok) folderSelect.value = s.folder || "";
    if (data.subscriptions) onUpdate(data.subscriptions, data.folders);
  });
  const folderForm = el("div", { class: "folder-edit" }, el("label", {}, "Folder", folderSelect));

  const checkBtn = el("button", { type: "button" }, s.checking ? "Checking…" : "Check now");
  if (s.checking) checkBtn.disabled = true;
  checkBtn.addEventListener("click", async () => {
    checkBtn.disabled = true;
    checkBtn.textContent = "Checking…";
    const { ok, data } = await api("/api/subscriptions/check", { url: s.url });
    if (!ok) say("That subscription is no longer in feeds.txt.", true);
    if (data.subscriptions) onUpdate(data.subscriptions, data.folders);
  });

  // Tag posts older than an age "don't show again" (red), which adds its points (−1000 by default).
  const ageInput = el("input", { type: "number", min: "0", step: "any", value: "1", required: "", "aria-label": `Age for ${s.title}` });
  const unitSelect = el("select", { "aria-label": "Unit" }, ...Object.keys(AGE_UNITS).map((u) => el("option", { value: u }, u)));
  unitSelect.value = "years";
  const redForm = el("form", { class: "red-edit" }, "Tag posts older than", ageInput, unitSelect,
    el("button", { type: "submit" }, "Don't show again"));
  redForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const older = `older than ${ageInput.value} ${unitSelect.value}`;
    if (!confirm(`Tag the posts in ${s.title} ${older} “don't show again”? Posts you've already tagged keep their tag.`)) return;
    const { ok, data } = await api("/api/subscriptions/red", { url: s.url, age: ageInput.value * AGE_UNITS[unitSelect.value] });
    say(ok ? `Tagged ${data.marked} post${data.marked === 1 ? "" : "s"} in ${s.title} ${older} “don't show again”.`
      : "Couldn't tag posts; is it still in feeds.txt?", !ok);
    if (data.subscriptions) onUpdate(data.subscriptions, data.folders);
  });

  const removeBtn = el("button", { type: "button", class: "danger" }, "Unsubscribe");
  removeBtn.addEventListener("click", async () => {
    if (!confirm(`Unsubscribe from ${s.title}? Its posts will disappear from the feed, along with which ones you opened or tagged.`)) return;
    const { ok, data } = await api("/api/subscriptions/remove", { url: s.url });
    say(ok ? `Unsubscribed from ${s.title}.` : "Couldn't unsubscribe; it may already be gone.", !ok);
    if (ok && onRemoved) return onRemoved();
    if (data.subscriptions) onUpdate(data.subscriptions, data.folders);
  });

  return { folderForm, redForm, actions: el("div", { class: "actions" }, checkBtn, removeBtn) };
}
