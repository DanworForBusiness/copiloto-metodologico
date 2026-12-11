/* Hub session only. No JWT/localStorage authentication, users or passwords. */
const ODOO_DASHBOARD_PREFIX = "/comercial/tablero-odoo";
let currentUser = null;
const dashboardStorage = {
  key(k) { if (!currentUser) throw new Error("Sin identidad del Hub"); return "dw.tablero-odoo:" + currentUser.id + ":" + k; },
  getItem(k) { return localStorage.getItem(this.key(k)); },
  setItem(k,v) { localStorage.setItem(this.key(k),v); },
  removeItem(k) { localStorage.removeItem(this.key(k)); }
};
function hubLogin() {
  window.top.location.href = "/platform?next=" + encodeURIComponent(ODOO_DASHBOARD_PREFIX + "/");
}
const _origFetch = window.fetch.bind(window);
window.fetch = async function(input, init = {}) {
  const response = await _origFetch(input, init);
  const url = typeof input === "string" ? input : input.url;
  if (response.status === 401 && url.startsWith(ODOO_DASHBOARD_PREFIX + "/api/")) hubLogin();
  return response;
};
async function initAuth() {
  const response = await fetch(ODOO_DASHBOARD_PREFIX + "/api/state/me", {credentials:"same-origin"});
  if (!response.ok) { if (response.status === 401) hubLogin(); return false; }
  currentUser = await response.json();
  const el = document.getElementById("auth-username");
  if (el) el.textContent = currentUser.display_name || currentUser.email;
  return true;
}
function logout() {
  if (window.parent !== window && typeof window.parent.dwLogout === "function") return window.parent.dwLogout();
  fetch("/api/auth/logout", {method:"POST",credentials:"same-origin"}).finally(() => { window.top.location.href = "/platform"; });
}
