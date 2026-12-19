// Login page: plain JavaScript.
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function login(username, password) {
  $("error").textContent = "";
  $("submit").disabled = true;
  try {
    const res = await fetch("/api/login", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(body.detail || "Could not log in");
    location.href = "/#" + body.home;
  } catch (e) {
    $("error").textContent = e.message;
  } finally {
    $("submit").disabled = false;
  }
}

$("login").addEventListener("submit", (e) => {
  e.preventDefault();
  login($("username").value.trim(), $("password").value);
});

(async function init() {
  try {
    const me = await fetch("/api/me");
    if (me.ok) { location.href = "/"; return; }
  } catch (_) { /* not logged in */ }
  const info = await fetch("/api/login-info").then((r) => r.json()).catch(() => null);
  if (!info) return;
  $("restaurant").textContent = info.restaurant;
  if (!info.demo_accounts.length) return;
  $("demo").hidden = false;
  $("demo-list").innerHTML = info.demo_accounts.map((a, i) =>
    `<button class="demo-btn" type="button" data-i="${i}">
       <span><b>${esc(a.name)}</b> <span class="r">· ${esc(a.username)}</span></span>
       <span class="r">${esc(a.role_label)}</span>
     </button>`).join("");
  $("demo-list").querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
    const a = info.demo_accounts[Number(b.dataset.i)];
    $("username").value = a.username;
    $("password").value = a.password;
    $("submit").focus();
  }));
})();
