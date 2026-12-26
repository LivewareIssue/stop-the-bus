"use strict";
// People's accounts: who is playing on this phone, their avatar, and their money.
//
// The server keeps the accounts, and accounts.py describes them. This phone only remembers which
// one is logged in, along with a copy of its name, avatar and balance, so that pages can show them
// straight away. Anything that changes an account is sent to the server.
const Money = {
  full: pennies => (pennies < 0 ? "−" : "") + "£" + (Math.abs(pennies) / 100).toFixed(2),
  brief: pennies => Math.abs(pennies) < 100 ? (pennies < 0 ? "−" : "") + Math.abs(pennies) + "p" : Money.full(pennies),
  change: pennies => (pennies > 0 ? "+" : "") + Money.brief(pennies),
};

const KEEPS_ACCOUNTS = true;   // The server says false here if it has nowhere to keep them

const Accounts = (() => {
const CURRENT = "stb-account", COPY = "stb-me", OLD_HISTORY = "stb-history", ANONYMOUS = "anonymous";
const MAX_NAME = 14;
const GAMES = { stopbus: ["Stop the Bus", "play/"], trumps: ["Trumps", "trumps/"], sevens: ["Sevens", "sevens/"], blob: ["Blob", "blob/"], whist: ["German whist", "whist/"], codenames: ["Codenames", "codenames/"] };   // Names and pages
const SITE = new URL("../", document.currentScript.src);   // The front page, wherever this page is
let onChange = () => {};

/* ---------- talking to the server ---------- */
// Throws what the server said if there is a problem, with `refused` set if it got that far
async function post(path, body) {
  let response;
  try { response = await fetch(new URL(path, SITE), { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) }); }
  catch (e) { throw new Error("No connection. Check your signal and try again."); }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw Object.assign(new Error(data.error || "The server could not do that (" + response.status + ")."), { refused: response.status === 400 });
  return data;
}
function ask(op, body) { return post("api/account", { op, me: chosen(), ...body }); }

/* ---------- who is playing ---------- */
function recall(key) { try { return localStorage.getItem(key); } catch (e) { return null; } }
function chosen() { return KEEPS_ACCOUNTS ? recall(CURRENT) : ANONYMOUS; }
// The account logged in on this phone, as it was when last heard of, or null. Nobody has chosen yet
// if isAnonymous() is false too
function current() {
  try { const copy = JSON.parse(recall(COPY)); return copy && copy.id === chosen() ? copy : null; } catch (e) { return null; }
}
function isAnonymous() { return chosen() === ANONYMOUS; }
function remember(id) {
  try { localStorage.setItem(CURRENT, id); } catch (e) { throw new Error("This browser wouldn’t remember you. Private browsing can cause that."); }
}
function use(person) { remember(person.id); keep(person); }
function logOut() {
  try { localStorage.removeItem(CURRENT); localStorage.removeItem(COPY); } catch (e) { /* it never remembered anyone */ }
}
// Take note of what the server says about somebody, if they are who is logged in here
function keep(person) {
  if (!person || person.id !== chosen()) return;
  const { id, name, look, balance, owed, overall } = person, copy = JSON.stringify({ id, name, look, balance, owed, overall });
  if (copy === recall(COPY)) return;
  try { localStorage.setItem(COPY, copy); } catch (e) { /* asked for again next time */ }
  onChange();
}
async function refresh() {
  if (!chosen() || isAnonymous()) return;
  try { keep((await ask("standing")).person); }
  catch (e) { if (!e.refused) throw e; logOut(); onChange(); }   // There is no such account
}

/* ---------- reading and changing accounts ---------- */
// Everybody's name, avatar and balance, and anything the daily check found wrong
function everyone() { return ask("everyone").then(found => { found.people.forEach(keep); return found; }); }
// One account with its loans, and its games too if it is the one logged in
function person(who) { return ask("person", { who }).then(found => { keep(found.person); return found.person; }); }
async function create(name) { use((await ask("create", { name, look: Avatar.random() })).person); }
async function change(op, body) { keep((await ask(op, body)).person); }

// Accounts were kept in the browser before the server had a database. Send it any that are still
// here, and put what was sent aside
async function copyOldAccounts() {
  const saved = KEEPS_ACCOUNTS && recall(OLD_HISTORY);
  if (!saved) return;
  let history = [], news = "";
  try { history = JSON.parse(saved); } catch (e) { /* nothing that can be sent */ }
  try {
    if (history.length) for (const { was, now } of (await ask("copy", { history })).renamed) news += "There was already an account called " + was + ", so the one from this phone is now " + now + ". ";
  } catch (e) {
    if (!e.refused) throw e;
    news = "The accounts on this phone couldn’t be copied to the server: " + e.message;
  }
  try { localStorage.removeItem(OLD_HISTORY); localStorage.setItem(OLD_HISTORY + "-copied", saved); } catch (e) { /* no room to keep it twice */ }
  if (news) alert(news.trim());
}
// Done once the server has been asked. `ready` is sooner if this phone already knows who is playing
const loaded = copyOldAccounts().then(refresh);
const ready = current() ? Promise.resolve() : loaded.catch(() => {});
loaded.catch(() => {});   // A page that needs the server says so itself

/* ---------- the games this phone has a place in, whoever is logged in ---------- */
// Newest first. Older Stop the Bus games only left their key
function phoneGames() {
  let list = [];
  try {
    list = JSON.parse(localStorage.getItem("stb-games") || "[]");
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i), id = key.slice(8);
      if (key.startsWith("stb-key-") && id && id !== "null" && !list.some(g => g.id === id)) list.push({ id, key: localStorage.getItem(key), kind: "stopbus", at: 0 });
    }
  } catch (e) { /* storage unavailable */ }
  return list.filter(g => g && g.id && g.key && GAMES[g.kind]).slice(0, 8);
}
function rememberGame(id, key, kind) {
  try {
    localStorage.setItem("stb-key-" + id, key);
    const list = JSON.parse(localStorage.getItem("stb-games") || "[]").filter(g => g.id !== id);
    list.unshift({ id, key, kind, at: Date.now() });
    localStorage.setItem("stb-games", JSON.stringify(list.slice(0, 12)));
  } catch (e) { /* not essential */ }
}
function forgetGame(id) {
  try {
    localStorage.removeItem("stb-key-" + id);
    localStorage.setItem("stb-games", JSON.stringify(JSON.parse(localStorage.getItem("stb-games") || "[]").filter(g => g.id !== id)));
  } catch (e) { /* not essential */ }
}
// The server's answer about a game, or to doing `op` in it. Throws what it said if there is a problem
function askAfter(id, key, op) { return post("api/game", { op: op || "state", game: id, key }); }
// The latest one that is still going, or null
async function currentGame() {
  for (const game of phoneGames()) {
    try {
      const { view, money, ended } = await askAfter(game.id, game.key);
      if (view.phase !== "game_over" && !ended && !(money && money.closed)) return game;
    } catch (e) { /* the server no longer has it, or there is no connection */ }
  }
  return null;
}
function gamePage(game) { return page(GAMES[game.kind][1] + "?g=" + encodeURIComponent(game.id)); }

/* ---------- invitations ---------- */
// The games whoever is logged in has been invited to and could still join. invites.py has the details
function invitations() { return post("api/invites", { op: "list", me: chosen() }).then(found => found.invites); }
function decline(invite) { return post("api/invites", { op: "decline", me: chosen(), game: invite.game }).then(found => found.invites); }
// Take a place in the game, and answer with the address of its page
async function join(invite) {
  const me = current();
  const { game, key } = await post("api/game", { op: "join", game: invite.game, code: invite.join, name: me.name, look: me.look, me: me.id, account: invite.money ? me.id : null });
  rememberGame(game, key, invite.kind);
  return gamePage({ id: game, kind: invite.kind });
}

/* ---------- days ---------- */
// Days end at 6am in the UK. Returns midnight UTC on the date something counts towards
const londonClock = new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/London", year: "numeric", month: "numeric", day: "numeric", hour: "numeric", hourCycle: "h23" });
function day(at) {
  const now = Object.fromEntries(londonClock.formatToParts(at).map(part => [part.type, Number(part.value)]));
  return Date.UTC(now.year, now.month - 1, now.day - (now.hour < 6 ? 1 : 0));
}
function dayName(midnight) { return new Date(midnight).toLocaleDateString("en-GB", { timeZone: "UTC", weekday: "short", day: "numeric", month: "short" }).replace(",", ""); }

/* ---------- getting around ---------- */
// The address of another of the site's pages, coming back to this one afterwards if asked
function page(path, back) {
  const url = new URL(path, SITE);
  if (back) url.searchParams.set("back", back === true ? location.pathname + location.search : back);
  return url.href;
}
// Where to go back to, if it is somewhere on this site
function wayBack() {
  const asked = new URLSearchParams(location.search).get("back");
  if (!asked) return null;
  try { const url = new URL(asked, location.href); return url.href.startsWith(SITE.href) ? url.href : null; } catch (e) { return null; }
}

return {
  GAMES, MAX_NAME, ready, loaded, listen(listener) { onChange = listener; },
  current, isAnonymous, use, playAnonymously: () => remember(ANONYMOUS), logOut, keep, refresh,
  everyone, person, create, rename: name => change("rename", { name }), setLook: look => change("look", { look: Avatar.clean(look) }), repay: amount => change("repay", { amount }),
  phoneGames, rememberGame, forgetGame, askAfter, currentGame, gamePage, day, dayName, page, wayBack,
  invitations, decline, join,
  wordSets: (op, details) => post("api/words", { op, ...details }),
};
})();
