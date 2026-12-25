"use strict";
// People's accounts: who is playing on this phone, their avatar, and their pretend money.
//
// For now all of it is kept in this browser. TODO.md says what has to change to keep it in a
// database instead. What is kept is a history: one list of everything that has happened, which is
// only ever added to. Balances, loans and results are worked out from it each time.
//   { t: "account", who, name, at }                    somebody created an account
//   { t: "name", who, name, at }                       they changed their name
//   { t: "look", who, look, at }                       they changed their avatar
//   { t: "loan", who, amount, why, kind, at }          the bank lent them money, to "start" or for "more"
//   { t: "repay", who, amount, at }                    they paid some back
//   { t: "paid", who, game, n, kind, what, count, amount, at }    a game cost them something
//   { t: "ended", who, game, n, kind, won, pot, refunded, at }    a game ended
// `who` is the account's id. A game is its id and `n`, which counts the games played in one room.
// Amounts are whole pennies.
const Money = {
  full: pennies => (pennies < 0 ? "−" : "") + "£" + (Math.abs(pennies) / 100).toFixed(2),
  brief: pennies => Math.abs(pennies) < 100 ? (pennies < 0 ? "−" : "") + Math.abs(pennies) + "p" : Money.full(pennies),
  change: pennies => (pennies > 0 ? "+" : "") + Money.brief(pennies),
};

const Accounts = (() => {
const HISTORY = "stb-history", CURRENT = "stb-account", ANONYMOUS = "anonymous";
const LOAN = 500, MAX_NAME = 14;
const GAMES = { stopbus: ["Stop the Bus", "play/"], trumps: ["Trumps", "trumps/"], sevens: ["Sevens", "sevens/"], blob: ["Blob", "blob/"] };   // Names and pages
const SITE = new URL("../", document.currentScript.src);   // The front page, wherever this page is

/* ---------- the history: the part a database would replace ---------- */
let readFrom = null, history = [];
function read() {
  let saved = null;
  try { saved = localStorage.getItem(HISTORY); } catch (e) { /* storage unavailable */ }
  if (saved !== readFrom) {
    try { history = JSON.parse(saved || "[]"); } catch (e) { history = []; }
    readFrom = saved;
  }
  return history;
}
function add(entries) {
  try { localStorage.setItem(HISTORY, JSON.stringify(read().concat(entries))); }
  catch (e) { throw new Error("This browser wouldn’t save it. Private browsing can cause that."); }
}

/* ---------- working out where everyone stands ---------- */
function apply(accounts, entry) {
  if (entry.t === "account") {
    accounts.set(entry.who, { id: entry.who, name: entry.name, look: null, balance: 0, owed: 0, overall: 0, loans: [], games: [] });
    return;
  }
  const account = accounts.get(entry.who);
  if (!account) return;
  if (entry.t === "name") account.name = entry.name;
  else if (entry.t === "look") account.look = entry.look;
  else if (entry.t === "loan" || entry.t === "repay") {
    const amount = entry.t === "loan" ? entry.amount : -entry.amount;
    account.balance += amount; account.owed += amount;
    account.loans.push({ why: entry.t === "loan" ? entry.why : "repay", kind: entry.kind, amount, owed: account.owed, at: entry.at });
  } else {
    let game = account.games.find(g => g.id === entry.game && g.n === entry.n);
    if (!game) { game = { id: entry.game, n: entry.n, kind: entry.kind, paid: {}, cost: 0, won: 0, pot: 0, ended: false, refunded: false, at: entry.at }; account.games.push(game); }
    if (entry.t === "paid") {
      const had = game.paid[entry.what] || { count: 0, amount: 0 };
      game.paid[entry.what] = { count: had.count + entry.count, amount: had.amount + entry.amount };
      game.cost += entry.amount; account.balance -= entry.amount;
    } else {
      Object.assign(game, { won: entry.won, pot: entry.pot, refunded: entry.refunded, ended: true, at: entry.at });
      account.balance += entry.won;
    }
  }
  account.overall = account.balance - account.owed;
}
function everyone() {
  const accounts = new Map();
  for (const entry of read()) apply(accounts, entry);
  return accounts;
}
function all() { return [...everyone().values()].sort((a, b) => a.name.localeCompare(b.name)); }
function get(id) { return everyone().get(id) || null; }

/* ---------- who is playing ---------- */
function chosen() { try { return localStorage.getItem(CURRENT); } catch (e) { return null; } }
function use(id) {
  try { localStorage.setItem(CURRENT, id); } catch (e) { throw new Error("This browser wouldn’t remember you. Private browsing can cause that."); }
}
// The account logged in on this phone, or null. Nobody has chosen yet if isAnonymous() is false too
function current() { return get(chosen()); }
function isAnonymous() { return chosen() === ANONYMOUS; }

function logOut() { try { localStorage.removeItem(CURRENT); } catch (e) { /* it never remembered anyone */ } }

// The name as it will be kept. Nobody but `who` may have it already
function tidyName(name, who) {
  const tidy = name.trim().replace(/\s+/g, " ").slice(0, MAX_NAME);
  if (!tidy) throw new Error("Type a name first.");
  if (all().some(a => a.id !== who && a.name.toLowerCase() === tidy.toLowerCase())) throw new Error("There is already an account called " + tidy + ".");
  return tidy;
}
function create(name) {
  const tidy = tidyName(name), who = [...crypto.getRandomValues(new Uint8Array(12))].map(b => b.toString(16).padStart(2, "0")).join(""), at = Date.now();
  add([{ t: "account", who, name: tidy, at }, { t: "look", who, look: Avatar.random(), at }, { t: "loan", who, amount: LOAN, why: "start", at }]);
  use(who);
}
function rename(who, name) {
  const tidy = tidyName(name, who);
  if (tidy !== get(who).name) add([{ t: "name", who, name: tidy, at: Date.now() }]);
}
function setLook(who, look) { add([{ t: "look", who, look: Avatar.clean(look), at: Date.now() }]); }
function repay(who, amount) {
  const account = get(who);
  if (!(amount > 0) || amount > Math.min(account.balance, account.owed)) throw new Error("You can’t repay that much.");
  add([{ t: "repay", who, amount, at: Date.now() }]);
}

/* ---------- games ---------- */
// Add whatever is new in what the server says a seat has paid and won. Doing it twice adds nothing.
// If a cost would take the account below zero, the bank lends it another £5 first
function recordGame(id, kind, money) {
  const account = money && get(money.account);
  if (!account) return;   // Not a game for money, or the account is on another phone
  const entries = [], at = Date.now(), rounds = money.past.map(result => ({ n: result.game, paid: result.paid, result }));
  if (money.game) rounds.push({ n: money.game, paid: money.paid });
  let balance = account.balance;
  for (const { n, paid, result } of rounds) {
    const known = account.games.find(g => g.id === id && g.n === n);
    if (known && known.ended) continue;
    for (const [what, count, amount] of paid) {
      const before = known && known.paid[what] || { count: 0, amount: 0 }, due = amount - before.amount;
      if (due <= 0) continue;
      for (; balance < due; balance += LOAN) entries.push({ t: "loan", who: account.id, amount: LOAN, why: "more", kind, at });
      entries.push({ t: "paid", who: account.id, game: id, n, kind, what, count: count - before.count, amount: due, at });
      balance -= due;
    }
    if (result) {
      entries.push({ t: "ended", who: account.id, game: id, n, kind, won: result.won, pot: result.pot, refunded: result.refunded, at: result.at * 1000 });
      balance += result.won;
    }
  }
  if (entries.length) add(entries);
}

// A game can end while this phone is looking elsewhere, so ask after the ones still going. A game
// the server no longer has gives the money back. Leaves out `open`, the game on screen
async function catchUp(open) {
  const before = read().length;
  for (const account of all()) for (const game of account.games.filter(g => !g.ended && g.id !== open)) {
    let key = null;
    try { key = localStorage.getItem("stb-key-" + game.id); } catch (e) { /* storage unavailable */ }
    try { recordGame(game.id, game.kind, (await askAfter(game.id, key)).money); }
    catch (e) {   // With no connection, it asks again next time
      if (/does not exist/.test(e.message)) add([{ t: "ended", who: account.id, game: game.id, n: game.n, kind: game.kind, won: game.cost, pot: 0, refunded: true, at: Date.now() }]);
    }
  }
  return read().length !== before;
}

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
function forgetGame(id) {
  try {
    localStorage.removeItem("stb-key-" + id);
    localStorage.setItem("stb-games", JSON.stringify(JSON.parse(localStorage.getItem("stb-games") || "[]").filter(g => g.id !== id)));
  } catch (e) { /* not essential */ }
}
// The server's answer about a game, or to doing `op` in it. Throws what it said if there is a problem
async function askAfter(id, key, op) {
  const response = await fetch(new URL("api/game", SITE), { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ op: op || "state", game: id, key }) });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  return data;
}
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

return { GAMES, LOAN, MAX_NAME, all, get, current, isAnonymous, use, playAnonymously: () => use(ANONYMOUS), logOut, create, rename, setLook, repay, recordGame, catchUp, phoneGames, forgetGame, askAfter, currentGame, gamePage, day, dayName, page, wayBack };
})();
