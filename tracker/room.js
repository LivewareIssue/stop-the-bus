"use strict";
// Shared by every online game on the site: cards, talking to the server, the waiting room, and the
// money if a game is played for it. Loaded after avatar.js, accounts.js and menu.js.
//
// A game's page loads this file, then calls startRoom() with a description of the game:
//   kind        the game's name on the server, e.g. "trumps"
//   name        its title
//   settings    choices for a new game: a number is { id, label, value, min, max }, and a pick
//               from a few is { id, label, value, options: [[text, value], ...] }
//               or, for a longer list, a drop-down with `choices` in place of `options`
//               or, for a slider, { id, label, value, levels: [text, ...] } with values from 1.
//               One with `forAgents` is only shown if there are any
//   minPlayers  the fewest players the game takes, if that is more than 2
//   maxPlayers  the most players the game takes
//   places      (main) => draw who is playing in the waiting room, if people choose their places.
//               Any agents fill whatever is left, so nobody chooses how many there are. The view
//               says when it is `ready` to start
//   extras      (block) => add anything else to the choices for a new game
//   board       true if the game has no hands of cards, and is drawn from the top down
//   waiting     view => true while nothing can happen until someone else acts
//   render      (main, actions) => draw the game from the global `view`
//
// A game starts as a waiting room that people join through one shared link. After joining,
// each person's own address carries their own key.

const SUITS = { S: ["♠︎", "spades", false], H: ["♥︎", "hearts", true], D: ["♦︎", "diamonds", true], C: ["♣︎", "clubs", false] };
const RANK_NAMES = { A: "Ace", J: "Jack", Q: "Queen", K: "King" };
const params = new URLSearchParams(location.search);
const GAME = params.get("g"), JOIN = params.get("j");
const NAME_KEY = "stb-name", KEY_KEY = "stb-key-" + GAME;

function recall(key) { try { return localStorage.getItem(key); } catch (e) { return null; } }
function remember(key, value) { try { localStorage.setItem(key, value); } catch (e) { /* not essential */ } }

// A person who took a place on this phone and opens the shared link again gets that place back
const KEY = params.get("k") || (GAME ? recall(KEY_KEY) : null);

let PAGE = null;            // the game description passed to startRoom
let view = null;            // the latest view of the game from the server
let viewedAt = 0;           // when it arrived
let busy = false;           // a request that changes the game is on its way
let problem = "";           // last error, shown in the footer
let looks = [];             // everyone's avatar, by seat, or null for a person without one
let money = null;           // the pot and what this seat has paid and won, if the game is for money
let ended = false;          // whether the host has ended the game
let inviting = [];          // who to invite to a new game once it is created
let lobby = { name: Accounts.current() ? Accounts.current().name : recall(NAME_KEY) || "", bots: 2, settings: {}, money: params.has("money"), agentsPay: false, prices: {} };
let invitees = [];          // everyone with an account, for the waiting room to invite
let invites = {};           // which of them are "here", "invited" or have "declined"
let polls = 0, pollTimer = null, shared = "";
let agentIn = null;         // seconds until an agent plays, or null if none is about to

/* ---------- drawing helpers ---------- */
function parse(code) { return { rank: code.slice(0, -1), suit: code.slice(-1) }; }
function cardName(code) { const c = parse(code); return (RANK_NAMES[c.rank] || c.rank) + " of " + SUITS[c.suit][1]; }
function cardText(code) { const c = parse(code); return c.rank + SUITS[c.suit][0]; }
function el(tag, cls, text) { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; }
function cardEl(code, onTap, extra) {
  const c = parse(code), s = SUITS[c.suit];
  const n = el(onTap ? "button" : "div", "card" + (s[2] ? " red" : "") + (extra ? " " + extra : ""));
  if (onTap) { n.type = "button"; n.disabled = busy; n.addEventListener("click", onTap); } else n.setAttribute("role", "img");
  n.setAttribute("aria-label", cardName(code));
  n.append(el("span", "rk", c.rank), el("span", "st", s[0]));
  return n;
}
function chip(code) {
  const n = el("span", "chip" + (SUITS[parse(code).suit][2] ? " red" : ""), cardText(code));
  n.setAttribute("aria-label", cardName(code));
  return n;
}
function lives(n) { return n + (n === 1 ? " life" : " lives"); }
function button(cls, onTap, disabled) {
  const b = el("button", cls); b.type = "button"; b.disabled = !!disabled || busy;
  b.addEventListener("click", onTap); return b;
}
function textButton(cls, text, onTap, disabled) { const b = button(cls, onTap, disabled); b.textContent = text; return b; }
function nameOf(seat) { return seat === view.you ? "You" : view.seats[seat].name; }
function stepper(value, min, max, onChange, step = 1, show = String) {
  const st = el("div", "stepper" + (step > 1 ? " wide" : ""));
  st.append(textButton("", "−", () => onChange(value - step), value <= min), el("output", null, show(value)),
            textButton("", "+", () => onChange(value + step), value >= max));
  return st;
}

function optionButtons(label, options, value, onChange) {
  const group = el("div", "options"); group.setAttribute("role", "group"); group.setAttribute("aria-label", label);
  for (const [text, option] of options) {
    const on = option === value, b = textButton("btn" + (on ? " on" : ""), text, () => onChange(option));
    b.setAttribute("aria-pressed", String(on)); group.append(b);
  }
  return group;
}
// Drawing the page again would open the list again on an iPhone, so choosing from it doesn't
function dropDown(setting, value) {
  const list = el("select"); list.setAttribute("aria-label", setting.label);
  for (const [text, choice] of setting.choices) list.append(new Option(text, choice, false, choice === value));
  list.addEventListener("change", () => { lobby.settings[setting.id] = list.value; });
  return list;
}
// Drawing the page again would stop a slider in the middle of being moved, so moving it doesn't
function slider(setting, value) {
  const box = el("div", "slider"), label = el("label", null, setting.label), range = el("input"), says = el("p", "note");
  range.type = "range"; range.id = label.htmlFor = setting.id; range.min = 1; range.max = setting.levels.length; range.value = value;
  const show = () => { says.textContent = setting.levels[range.value - 1]; range.setAttribute("aria-valuetext", says.textContent); };
  range.addEventListener("input", () => { lobby.settings[setting.id] = Number(range.value); show(); });
  show(); box.append(label, range, says); return box;
}
function settingRow(setting, value, onChange) {
  if (setting.levels) return slider(setting, value);
  const row = el("div", "field");
  row.append(el("label", null, setting.label), setting.choices ? dropDown(setting, value) : setting.options ? optionButtons(setting.label, setting.options, value, onChange) : stepper(value, setting.min, setting.max, onChange, setting.step, setting.show));
  return row;
}

// The picture beside a player's name
function pictureOf(look, name, agent) {
  const n = agent ? Avatar.bot() : look ? Avatar.draw(look, { crop: "head" }) : Avatar.initial(name);
  n.classList.add("face"); return n;
}
function face(seat) { const s = view.seats[seat]; return pictureOf(looks[seat], s.name, s.kind === "bot"); }

/* ---------- talking to the server ---------- */
async function api(body) {
  let wait = 400;
  for (let attempt = 0; ; attempt++) {
    let response;
    try {
      response = await fetch(new URL("../api/game", location.href), { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
    } catch (e) {
      if (attempt >= 3) throw new Error("No connection. Check your signal and try again.");
      await new Promise(r => setTimeout(r, wait)); wait *= 2; continue;
    }
    // The server allows very few requests at once, so a busy answer just means "ask again"
    if ((response.status === 429 || response.status >= 500) && attempt < 3) { await new Promise(r => setTimeout(r, wait)); wait *= 2; continue; }
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || "The server could not do that (" + response.status + ").");
    return data;
  }
}
// Keep the latest answer about the game, and what it says about the balance of whoever is playing
function take(data) {
  view = data.view; viewedAt = Date.now(); looks = data.looks; money = data.money || null; ended = data.ended; invites = data.invites || {};
  Accounts.keep(money && money.you);
  Menu.show(money && { pot: money.game ? money.pot : null, person: money.you });
}
async function send(body) {
  if (busy) return;
  busy = true; problem = ""; render();
  try {
    const data = await api(Object.assign({ game: GAME, key: KEY }, body));
    if (data.view) { agentIn = data.agent_in ?? null; take(data); }
  } catch (e) { problem = e.message; }
  busy = false; polls = 0; render();
}
function act(action) { return send({ op: "act", action, version: view.version }); }

async function refresh() {
  try {
    const data = await api({ op: "state", game: GAME, key: KEY, version: view ? view.version : null });
    agentIn = data.agent_in ?? null;
    if (data.view) { polls = 0; problem = ""; take(data); render(); }
    else if (problem) { problem = ""; render(); }
  } catch (e) { problem = e.message; agentIn = null; render(); }
  if (KEEPS_ACCOUNTS && view && view.phase === "lobby" && !ended) findInvitees();
}
// Someone may have only just made their account
async function findInvitees() {
  try {
    const found = (await Accounts.everyone()).people.map(({ id, name, look }) => ({ id, name, look }));
    if (JSON.stringify(found) !== JSON.stringify(invitees)) { invitees = found; if (GAME) render(); else drawInvitePicker(); }
  } catch (e) { /* the link still works */ }
}
// Ask again only while something can change without us: another person's move or arrival.
function waitingOnSomeoneElse() {
  if (!view || ended || (money && money.closed)) return false;
  return view.phase === "lobby" || PAGE.waiting(view);
}
function schedulePoll() {
  clearTimeout(pollTimer);
  if (!GAME || !KEY || document.hidden || busy || !waitingOnSomeoneElse()) return;
  // An agent plays when it is asked for after its turn falls due. Otherwise ease off if nothing happens
  const delay = Math.min(agentIn !== null ? agentIn * 1000 + 50 : Infinity, polls < 45 ? 2000 : polls < 120 ? 5000 : 15000);
  pollTimer = setTimeout(async () => { polls += 1; await refresh(); schedulePoll(); }, delay);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden && GAME && KEY && PAGE) { polls = 0; refresh().then(schedulePoll); } });

/* ---------- money ---------- */
// What each game charges for, and the usual price of each. money.py has the same prices, and checks
// any that the host changes
const PRICES = {
  sevens: [["start", "To start", 10], ["knock", "Each knock", 5]],
  blob: [["start", "To start", 20], ["blob", "Each blob", 5]],
  trumps: [["hand", "Each hand", 10]],
  stopbus: [["life", "Each life", 20]],
  whist: [["start", "To start", 20]],
};
const PRICE_STEP = 5, HIGHEST_PRICE = 100;
// Prices in words, for the waiting room
const PRICES_TEXT = {
  sevens: p => Money.brief(p.start) + " to start and " + Money.brief(p.knock) + " a knock.",
  blob: p => Money.brief(p.start) + " to start and " + Money.brief(p.blob) + " a blob.",
  trumps: p => Money.brief(p.hand) + " for each hand you’re in, and free on a dog’s chance.",
  stopbus: (p, lives) => Money.brief(p.life) + " a life" + (lives ? ", so " + Money.brief(p.life * lives) + " to join." : " to join."),
  whist: p => Money.brief(p.start) + " to start.",
};
function pricesText(prices, lives) { return PRICES_TEXT[PAGE.kind](prices, lives) + " The winner takes the lot."; }
function agentsText(play) { return play ? "The bank pays for the agents, and keeps the pot if one wins." : "Agents don’t pay. If one wins, everyone gets their money back."; }
const ON_OFF = [["Off", false], ["On", true]];
function loginButton(text, back) { return textButton("btn primary", text, () => { location.href = Accounts.page("login/", back); }); }

function renderMoneyChoice(block) {
  if (!KEEPS_ACCOUNTS || !PRICES[PAGE.kind]) return;
  block.append(settingRow({ label: "Money", options: ON_OFF }, lobby.money, on => { lobby.money = on; render(); }));
  if (!lobby.money) return;
  for (const [id, label] of PRICES[PAGE.kind]) {
    block.append(settingRow({ label, min: PRICE_STEP, max: HIGHEST_PRICE, step: PRICE_STEP, show: Money.brief }, lobby.prices[id], price => { lobby.prices[id] = price; render(); }));
  }
  if (PAGE.kind === "stopbus") block.append(el("p", "note", "That’s " + Money.brief(lobby.prices.life * lobby.settings.lives) + " each to join."));
  if (!lobby.bots) return;
  block.append(settingRow({ label: "Agents play for money", options: ON_OFF }, lobby.agentsPay, on => { lobby.agentsPay = on; render(); }), el("p", "note", agentsText(lobby.agentsPay)));
}

// Who got the pot, and what that means for you. Goes above the Play again button
function moneyResult() {
  const last = money.past[money.past.length - 1], change = last.won - last.paid.reduce((sum, cost) => sum + cost[2], 0);
  const names = last.winners.map(nameOf), pot = "the " + Money.brief(last.pot) + " pot.";
  const who = last.refunded ? "Nobody takes the pot, so everyone gets their money back."
    : last.winners.every(seat => view.seats[seat].kind === "bot") ? "The bank keeps " + pot
    : names.length > 1 ? names.slice(0, -1).join(", ") + " and " + names[names.length - 1] + " share " + pot
    : names[0] + (names[0] === "You" ? " get " : " gets ") + pot;
  const row = el("div", "money-result");
  row.append(el("span", null, who), el("b", Menu.tone(change), change > 0 ? "You gained " + Money.brief(change) : change < 0 ? "You lost " + Money.brief(-change) : "You broke even"));
  return row;
}

/* ---------- starting and joining ---------- */
// Your avatar and name, or a box for your name if you aren't logged in or the game isn't for money
function nameField(block, forMoney) {
  const me = Accounts.current();
  if (forMoney && !me) return;
  if (forMoney) {
    const row = el("div", "playing-as"); row.append(pictureOf(me.look, me.name), el("b", null, me.name), el("span", "sub", Money.full(me.balance)));
    block.append(row); return;
  }
  const nl = el("label", null, "Your name"); nl.htmlFor = "name";
  const input = el("input"); input.type = "text"; input.id = "name"; input.maxLength = 14; input.value = lobby.name; input.autocomplete = "nickname";
  input.addEventListener("input", () => { lobby.name = input.value; });
  block.append(nl, input);
}
// What everyone else in the game is told about you, and the account a game for money is played with
function introduction(forMoney) {
  const me = Accounts.current();
  if (!forMoney) remember(NAME_KEY, lobby.name);
  return { name: forMoney ? me.name : lobby.name, look: me ? me.look : null, me: me ? me.id : null, account: forMoney ? me.id : null };
}
function memberUrl(game, key) { return "?g=" + encodeURIComponent(game) + "&k=" + encodeURIComponent(key); }

function inviteeRow(p, note, b) {
  const row = el("div", "invite-row"), who = el("b", null, p.name);
  if (note) who.append(el("small", null, note));
  b.setAttribute("aria-label", b.textContent + " " + p.name);
  row.append(pictureOf(p.look, p.name), who, b); return row;
}
// Everyone else with an account, to pick from for a new game. They are invited once it is created.
// The list is filled in by itself, because drawing the whole page again would close a drop-down
const invitePicker = el("section", "block tight");
function drawInvitePicker() {
  const me = Accounts.current(), others = invitees.filter(p => !(me && p.id === me.id));
  invitePicker.replaceChildren(el("span", "label", "Invite a player"));
  invitePicker.style.display = others.length && !(PAGE.maxPlayers === 2 && lobby.bots) ? "" : "none";
  for (const p of others) {
    const on = inviting.includes(p.id);
    const b = textButton("btn" + (on ? " on" : ""), on ? "Inviting" : "Invite", () => {
      inviting = on ? inviting.filter(id => id !== p.id) : [...inviting, p.id].slice(1 - PAGE.maxPlayers);   // The last ones chosen, if there isn't room for them all
      lobby.bots = Math.min(lobby.bots, PAGE.maxPlayers - 1 - inviting.length);
      render();
    });
    b.setAttribute("aria-pressed", String(on)); invitePicker.append(inviteeRow(p, null, b));
  }
}

function renderCreate(main, actions) {
  const block = el("section", "block");
  nameField(block, lobby.money);
  const settings = forAgents => { for (const setting of PAGE.settings || []) if (!setting.forAgents === !forAgents) block.append(settingRow(setting, lobby.settings[setting.id], v => { lobby.settings[setting.id] = v; render(); })); };
  settings(false);
  const setBots = v => { lobby.bots = v; if (PAGE.maxPlayers === 2 && v) inviting = []; render(); };
  const agents = PAGE.maxPlayers === 2 ? { label: "Play against", options: [["Agent", 1], ["Person", 0]] } : { label: "Agents", min: 0, max: PAGE.maxPlayers - 1 - inviting.length };
  if (PAGE.extras) PAGE.extras(block);
  if (!PAGE.places) block.append(settingRow(agents, lobby.bots, setBots));
  if (lobby.bots) settings(true);
  renderMoneyChoice(block);
  if (PAGE.maxPlayers > 2 && !PAGE.places) block.append(el("p", "note", "You can change the agents again in the waiting room. A game has " + (PAGE.minPlayers || 2) + " to " + PAGE.maxPlayers + " players in all."));
  main.append(block, invitePicker); drawInvitePicker();
  if (lobby.money && !Accounts.current()) { actions.append(loginButton("Log in to play for money", location.pathname + "?money=1")); return; }
  actions.append(textButton("btn primary", busy ? "Setting up…" : "Create game", async () => {
    busy = true; problem = ""; render();
    try {
      const choices = { op: "create", kind: PAGE.kind, bots: lobby.bots, money: lobby.money, agents_pay: lobby.money && lobby.agentsPay, prices: lobby.prices, invite: inviting };
      const data = await api(Object.assign(choices, introduction(lobby.money), lobby.settings));
      Accounts.rememberGame(data.game, data.key, PAGE.kind);
      location.replace(memberUrl(data.game, data.key));
    } catch (e) { problem = e.message; busy = false; render(); }
  }));
}

function renderJoin(main, actions) {
  const block = el("section", "block");
  block.append(el("span", "label", "You have been invited"));
  block.append(el("p", "note", "Join a game of " + PAGE.name + ". You play on this phone" + (PAGE.board ? "." : " and only you see your cards.")));
  const forMoney = params.has("m");   // The link says so. The server checks
  nameField(block, forMoney);
  main.append(block);
  if (forMoney && !Accounts.current()) { actions.append(loginButton("Log in to join", true)); return; }
  actions.append(textButton("btn primary", busy ? "Joining…" : "Join the game", async () => {
    busy = true; problem = ""; render();
    try {
      const data = await api(Object.assign({ op: "join", game: GAME, code: JOIN }, introduction(forMoney)));
      Accounts.rememberGame(data.game, data.key, PAGE.kind);
      location.replace(memberUrl(data.game, data.key));
    } catch (e) { problem = e.message; busy = false; render(); }
  }));
}

function inviteLink() { return location.origin + location.pathname + "?g=" + encodeURIComponent(GAME) + "&j=" + encodeURIComponent(view.join) + (money ? "&m=1" : ""); }
// Everyone with an account who isn't here yet. An invitation turns up on their All games page
function renderInvitees(main) {
  const me = Accounts.current(), others = invitees.filter(p => invites[p.id] !== "here" && !(me && p.id === me.id));
  if (!others.length) return;
  const block = el("section", "block tight"); block.append(el("span", "label", "Invite a player"));
  for (const p of others) {
    const asked = invites[p.id] === "invited";
    block.append(inviteeRow(p, invites[p.id] === "declined" ? "Declined" : null, textButton("btn", asked ? "Invited" : "Invite", () => send({ op: "invite", who: p.id }), asked)));
  }
  main.append(block);
}
function renderWaitingRoom(main, actions) {
  const total = view.people.length + view.bots;

  const invite = el("section", "block");
  invite.append(el("span", "label", "Send this link to the other players"));
  invite.append(el("p", "link", inviteLink()));
  const two = el("div", "two");
  const manual = () => { shared = "Press and hold the link to copy it."; render(); };
  const copy = () => { try { navigator.clipboard.writeText(inviteLink()).then(() => { shared = "Copied."; render(); }, manual); } catch (e) { manual(); } };
  if (navigator.share) two.append(textButton("btn primary", "Share link", () => { navigator.share({ title: PAGE.name, text: "Join my game of " + PAGE.name, url: inviteLink() }).catch(() => {}); }));
  two.append(textButton("btn", "Copy link", copy));
  invite.append(two, el("p", "note", shared || "One link for everyone. Each person who opens it takes a place, until the " + (PAGE.board ? "game starts." : "cards are dealt.")));
  // Nobody else can join a full game. Agents that only fill places give them up to people
  if ((PAGE.places ? view.people.length : total) < view.max_players) { renderInvitees(main); main.append(invite); }
  if (PAGE.places) PAGE.places(main); else renderSeated(main, total);
  if (money) {
    const block = el("section", "block"); block.append(el("span", "label", "For money"), el("p", "note", pricesText(money.prices, view.starting_lives)));
    if (view.bots) block.append(el("p", "note", agentsText(money.agents)));
    main.append(block);
  }

  if (!view.host) actions.append(el("p", "wait", "Waiting for " + view.people[0] + (PAGE.board ? " to start…" : " to deal…")));
  else if (PAGE.board) actions.append(textButton("btn primary", view.ready ? "Start the game" : "Each team needs a clue-giver and a guesser", () => send({ op: "start" }), !view.ready), el("p", "note", "Start once everyone is here. Nobody can take a place after that."));
  else {
    actions.append(textButton("btn primary", total < view.min_players ? "Needs at least " + view.min_players + " players" : "Deal the cards to " + total + " players", () => send({ op: "start" }), total < view.min_players));
    actions.append(el("p", "note", "Deal once everyone is here. Nobody can take a place after that."));
  }
}

function renderSeated(main, total) {
  const who = el("section", "block tight");
  who.append(el("span", "label", total + (total === 1 ? " player" : " players") + " so far"));
  view.people.forEach((name, i) => {
    const row = el("div", "seat"), tags = [];
    if (i === view.you) tags.push("you");
    if (i === 0) tags.push("host");
    row.append(pictureOf(looks[i], name), el("div", "who", name), el("div", "did dim", tags.join(", ")));
    who.append(row);
  });
  const agents = el("div", "field"); agents.style.paddingTop = "8px";
  agents.append(el("label", null, view.bots === 1 ? "1 agent" : view.bots + " agents"));
  if (view.host) agents.append(stepper(view.bots, 0, view.max_players - view.people.length, v => send({ op: "bots", bots: v })));
  who.append(agents);
  main.append(who);
}

/* ---------- the page ---------- */
function render() {
  const main = document.getElementById("main"), actions = document.getElementById("actions");
  const top = main.scrollTop, scrolledUp = top + main.clientHeight < main.scrollHeight - 8;
  main.textContent = ""; actions.textContent = "";
  const status = document.getElementById("status");
  status.textContent = problem; status.className = "status" + (problem ? " warn" : "");

  if (!GAME) { renderCreate(main, actions); main.scrollTop = top; }
  else if (!KEY) { if (JOIN) renderJoin(main, actions); else actions.append(el("p", "wait", "This link is missing its key. Ask for the invitation link again.")); }
  else if (!view) {
    actions.append(el("p", "wait", problem ? "Could not load the game." : "Loading the game…"));
    if (problem) actions.append(textButton("btn", "Try again", () => { problem = ""; render(); refresh().then(schedulePoll); }));
  }
  else if (ended && view.phase !== "game_over") actions.append(el("p", "wait", "The host ended this game" + (money && money.closed ? ", so everyone got their money back." : ".")));
  else if (view.phase === "lobby") { renderWaitingRoom(main, actions); main.scrollTop = top; }
  else if (money && money.closed) actions.append(el("p", "wait", "This game closed after a day without a move, so everyone got their money back."));
  else {
    PAGE.render(main, actions);
    if (money && view.phase === "game_over") actions.lastElementChild.before(moneyResult());
    if (ended) actions.lastElementChild.replaceWith(el("p", "wait", "The host ended this game."));   // In place of Play again
    // Leave someone who has scrolled up to watch the others where they are until it is their turn
    main.scrollTop = PAGE.board || (scrolledUp && PAGE.waiting(view)) ? top : main.scrollHeight;
  }
  schedulePoll();
}

function startRoom(page) {
  PAGE = page;
  document.getElementById("title").textContent = page.name;
  for (const setting of page.settings || []) lobby.settings[setting.id] = setting.value;
  for (const [id, , usual] of PRICES[page.kind] || []) lobby.prices[id] = usual;
  lobby.bots = Math.min(lobby.bots, page.maxPlayers - 1);
  // Put a person's own key in the address, so reloading or bookmarking brings back their place
  if (GAME && KEY && !params.get("k")) history.replaceState(null, "", memberUrl(GAME, KEY));
  if (GAME && KEY) { Accounts.rememberGame(GAME, KEY, page.kind); Menu.backTo = location.pathname + "?g=" + encodeURIComponent(GAME); }
  render();
  // Someone whose account this phone hadn't heard of yet can now be shown who they are playing as
  if (!GAME && !Accounts.current()) Accounts.ready.then(() => { const me = Accounts.current(); if (me) { lobby.name = lobby.name || me.name; render(); } });
  if (GAME && KEY) refresh().then(schedulePoll);
  if (!GAME && KEEPS_ACCOUNTS) { findInvitees(); setInterval(() => { if (!document.hidden) findInvitees(); }, 5000); }
}
