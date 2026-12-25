"use strict";
// The top bar and the menu, on every page. Loaded after avatar.js and accounts.js, and before the
// page's own script. It adds itself to the page's <header>.
//   Menu.show(figures)   what the bar shows beside the menu button. Left alone, it is the balance of
//                        whoever is logged in. null is nothing, and { pot, person } is for a game
//   Menu.refresh()       draw it again. It does this by itself when an account changes
//   Menu.backTo          the address of the game being played, for the pages the menu opens
const Menu = (() => {
let figures;
let current;   // The game still going on this phone, or null. Not known until the menu has been opened
const bar = make("div", "bar"), sheet = make("dialog", "sheet");
sheet.setAttribute("aria-label", "Menu");

function make(tag, cls, text) { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; }
function iconButton(label, lines, onTap) {
  const b = make("button", "burger"); b.type = "button"; b.setAttribute("aria-label", label);
  b.innerHTML = `<svg viewBox="0 0 22 22" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" aria-hidden="true"><path d="${lines}"/></svg>`;
  b.addEventListener("click", onTap); return b;
}
const burger = iconButton("Menu", "M2 5 H20 M2 11 H20 M2 17 H20", () => {
  fill(); sheet.showModal(); Accounts.refresh().catch(() => {});   // It shows the last balance it knew
  if (!Menu.backTo && (Accounts.current() || !KEEPS_ACCOUNTS)) Accounts.currentGame().then(game => { current = game; drawCurrent(); });
});

function drawBar() {
  const account = figures === undefined ? Accounts.current() : figures && figures.person;
  bar.replaceChildren();
  if (figures && figures.pot != null) bar.append(make("span", "bar-pot", "Pot " + Money.brief(figures.pot)));
  if (account) {
    const balance = make("b", "bar-balance", Money.full(account.balance));
    balance.setAttribute("role", "img"); balance.setAttribute("aria-label", "Your balance: " + Money.full(account.balance)); bar.append(balance);
  }
  bar.append(burger);
}

// The balance, what is owed, and how far up or down that leaves someone
function standing(account, title) {
  const list = make("dl", "standing");
  const row = (name, value, cls) => list.append(make("dt", cls, name), make("dd", cls, value));
  row(title || "Balance", Money.full(account.balance), "first");
  row("Owed to the bank", Money.full(account.owed));
  row("Overall", Money.change(account.overall));
  list.lastChild.className = tone(account.overall);
  return list;
}
function tone(pennies) { return pennies > 0 ? "up" : pennies < 0 ? "down" : ""; }

function links(title, entries) {
  const nav = make("nav", "sheet-links");
  if (title) nav.append(make("span", "label", title));
  for (const [text, path] of entries) { const a = make("a", null, text); a.href = Accounts.page(path, Menu.backTo); nav.append(a); }
  return nav;
}
// On a game's own page that game is the current one, so there is nowhere to go but back to it
const currentLink = make("a");
currentLink.addEventListener("click", event => { if (Menu.backTo) { event.preventDefault(); sheet.close(); } });
function drawCurrent() {
  const game = Menu.backTo ? Accounts.phoneGames()[0] : current;
  currentLink.replaceChildren("Current game", make("small", null, game ? Accounts.GAMES[game.kind][0] : game === null ? "None" : ""));
  if (game) currentLink.href = Accounts.gamePage(game); else currentLink.removeAttribute("href");
}
function gameLinks() {
  const nav = links("Games", [["All games", ""]]);
  nav.firstChild.after(currentLink); drawCurrent(); return nav;
}
function fill() {
  const account = Accounts.current(), inside = make("div", "sheet-in"), top = make("div", "sheet-top"), who = make("div", "sheet-who");
  if (account) {
    const settings = make("a", "sheet-face"); settings.href = Accounts.page("settings/", Menu.backTo);
    settings.append(Avatar.draw(account.look, { name: "Settings", crop: "head" }));
    who.append(make("b", null, account.name)); top.append(settings);
  }
  top.append(who, iconButton("Close the menu", "M4 4 L18 18 M18 4 L4 18", () => sheet.close()));
  inside.append(top);
  if (account) inside.append(standing(account), gameLinks(), links("History", [["Game history", "account/?tab=games"], ["Loan history", "account/?tab=loans"], ["Everyone’s balances", "account/?tab=everyone"]]));
  else inside.append(KEEPS_ACCOUNTS ? links(null, [["Log in", "login/"], ["Create a new account", "login/?new=1"]]) : gameLinks());
  sheet.replaceChildren(inside);
}
function refresh() { drawBar(); if (sheet.open) fill(); }

sheet.addEventListener("click", event => { if (event.target === sheet) sheet.close(); });   // Beside the menu
document.querySelector("header").append(bar); document.body.append(sheet);
drawBar();
Accounts.listen(refresh);
// Who is logged in can change in another tab, or while the browser had this page set aside
window.addEventListener("storage", refresh);
window.addEventListener("pageshow", event => { if (event.persisted) { sheet.close(); refresh(); } });

return { backTo: null, show(next) { figures = next; refresh(); }, refresh, standing, tone };
})();
