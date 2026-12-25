"use strict";
// Shared by every online game on the site: cards, talking to the server, and the waiting room.
//
// A game's page loads this file, then calls startRoom() with a description of the game:
//   kind        the game's name on the server, e.g. "trumps"
//   name        its title
//   blurb       a sentence for the "new game" screen
//   settings    choices for a new game: a number is { id, label, value, min, max }, and a pick
//               from a few is { id, label, value, options: [[text, value], ...] }. If the value
//               is a list, any number of the options can be on
//   minPlayers  the fewest players the game takes, if that is more than 2
//   maxPlayers  the most players the game takes
//   subtitle    view => text for the top-right corner while playing
//   waiting     view => true while nothing can happen until someone else acts
//   render      (main, actions) => draw the game from the global `view`
//
// A game starts as a waiting room that people join through one shared link. After joining,
// each person's own address carries their own key.

const SUITS = { S: ["♠︎", "spades", false], H: ["♥︎", "hearts", true], D: ["♦︎", "diamonds", true], C: ["♣︎", "clubs", false] };
const RANK_NAMES = { A: "Ace", J: "Jack", Q: "Queen", K: "King" };
const params = new URLSearchParams(location.search);
const GAME = params.get("g"), JOIN = params.get("j");
const NAME_KEY = "stb-name", KEY_KEY = "stb-key-" + GAME, GAMES_KEY = "stb-games";

function recall(key) { try { return localStorage.getItem(key); } catch (e) { return null; } }
function remember(key, value) { try { localStorage.setItem(key, value); } catch (e) { /* not essential */ } }

// A person who took a place on this phone and opens the shared link again gets that place back
const KEY = params.get("k") || (GAME ? recall(KEY_KEY) : null);

let PAGE = null;            // the game description passed to startRoom
let view = null;            // the latest view of the game from the server
let busy = false;           // a request that changes the game is on its way
let problem = "";           // last error, shown in the footer
let lobby = { name: recall(NAME_KEY) || "", bots: 2, settings: {} };
let polls = 0, pollTimer = null, shared = "";
let agentIn = null;         // seconds until an agent plays, or null if none is about to

// Keep a short list of this phone's games, so the home page can offer to carry on with them
function rememberGame(id, key, kind) {
  remember("stb-key-" + id, key);
  try {
    const list = JSON.parse(recall(GAMES_KEY) || "[]").filter(g => g.id !== id);
    list.unshift({ id, key, kind, at: Date.now() });
    remember(GAMES_KEY, JSON.stringify(list.slice(0, 12)));
  } catch (e) { /* not essential */ }
}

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
function stepper(value, min, max, onChange) {
  const st = el("div", "stepper");
  st.append(textButton("", "−", () => onChange(value - 1), value <= min), el("output", null, String(value)),
            textButton("", "+", () => onChange(value + 1), value >= max));
  return st;
}

function optionButtons(label, options, value, onChange) {
  const group = el("div", "options"); group.setAttribute("role", "group"); group.setAttribute("aria-label", label);
  const many = Array.isArray(value);
  for (const [text, option] of options) {
    const on = many ? value.includes(option) : option === value;
    const next = () => many ? options.map(o => o[1]).filter(o => (o === option) !== value.includes(o)) : option;
    const b = textButton("btn" + (on ? " on" : ""), text, () => onChange(next()));
    b.setAttribute("aria-pressed", String(on)); group.append(b);
  }
  return group;
}
function settingRow(setting, value, onChange) {
  const row = el("div", "field");
  row.append(el("label", null, setting.label), setting.options ? optionButtons(setting.label, setting.options, value, onChange) : stepper(value, setting.min, setting.max, onChange));
  return row;
}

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
async function send(body) {
  if (busy) return;
  busy = true; problem = ""; render();
  try {
    const data = await api(Object.assign({ game: GAME, key: KEY }, body));
    if (data.view) { view = data.view; agentIn = data.agent_in ?? null; }
  } catch (e) { problem = e.message; }
  busy = false; polls = 0; render();
}
function act(action) { return send({ op: "act", action, version: view.version }); }

async function refresh() {
  try {
    const data = await api({ op: "state", game: GAME, key: KEY, version: view ? view.version : null });
    agentIn = data.agent_in ?? null;
    if (data.view) { view = data.view; polls = 0; problem = ""; render(); }
    else if (problem) { problem = ""; render(); }
  } catch (e) { problem = e.message; agentIn = null; render(); }
}
// Ask again only while something can change without us: another person's move or arrival.
function waitingOnSomeoneElse() {
  if (!view) return false;
  return view.phase === "lobby" || PAGE.waiting(view);
}
function schedulePoll() {
  clearTimeout(pollTimer);
  if (!GAME || !KEY || document.hidden || busy || !waitingOnSomeoneElse()) return;
  // An agent plays when it is asked for after its turn falls due. Otherwise ease off if nothing happens
  const delay = agentIn !== null ? agentIn * 1000 + 50 : polls < 45 ? 2000 : polls < 120 ? 5000 : 15000;
  pollTimer = setTimeout(async () => { polls += 1; await refresh(); schedulePoll(); }, delay);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden && GAME && KEY && PAGE) { polls = 0; refresh().then(schedulePoll); } });

/* ---------- starting and joining ---------- */
function nameField(block) {
  const nl = el("label", null, "Your name"); nl.htmlFor = "name";
  const input = el("input"); input.type = "text"; input.id = "name"; input.maxLength = 14; input.value = lobby.name; input.autocomplete = "nickname";
  input.addEventListener("input", () => { lobby.name = input.value; });
  block.append(nl, input);
}
function memberUrl(game, key) { return "?g=" + encodeURIComponent(game) + "&k=" + encodeURIComponent(key); }

function renderCreate(main, actions) {
  document.getElementById("sub").textContent = "New game";
  const block = el("section", "block");
  block.append(el("span", "label", "New game"));
  block.append(el("p", "note", PAGE.blurb + " Everyone plays on their own phone. You get one link to send to the other players, and you choose how many agents sit in."));
  nameField(block);
  for (const setting of PAGE.settings || []) block.append(settingRow(setting, lobby.settings[setting.id], v => { lobby.settings[setting.id] = v; render(); }));
  const bt = el("div", "field"); bt.append(el("label", null, "Agents"), stepper(lobby.bots, 0, PAGE.maxPlayers - 1, v => { lobby.bots = v; render(); }));
  block.append(bt);
  block.append(el("p", "note", "You can change the agents again in the waiting room. A game has " + (PAGE.minPlayers || 2) + " to " + PAGE.maxPlayers + " players in all."));
  main.append(block);
  actions.append(textButton("btn primary", busy ? "Setting up…" : "Create game", async () => {
    busy = true; problem = ""; render();
    try {
      remember(NAME_KEY, lobby.name);
      const data = await api(Object.assign({ op: "create", kind: PAGE.kind, name: lobby.name, bots: lobby.bots }, lobby.settings));
      rememberGame(data.game, data.key, PAGE.kind);
      location.replace(memberUrl(data.game, data.key));
    } catch (e) { problem = e.message; busy = false; render(); }
  }));
}

function renderJoin(main, actions) {
  document.getElementById("sub").textContent = "Invitation";
  const block = el("section", "block");
  block.append(el("span", "label", "You have been invited"));
  block.append(el("p", "note", "Join a game of " + PAGE.name + ". You play on this phone and only you see your cards."));
  nameField(block);
  main.append(block);
  actions.append(textButton("btn primary", busy ? "Joining…" : "Join the game", async () => {
    busy = true; problem = ""; render();
    try {
      remember(NAME_KEY, lobby.name);
      const data = await api({ op: "join", game: GAME, code: JOIN, name: lobby.name });
      rememberGame(data.game, data.key, PAGE.kind);
      location.replace(memberUrl(data.game, data.key));
    } catch (e) { problem = e.message; busy = false; render(); }
  }));
}

function inviteLink() { return location.origin + location.pathname + "?g=" + encodeURIComponent(GAME) + "&j=" + encodeURIComponent(view.join); }
function renderWaitingRoom(main, actions) {
  document.getElementById("sub").textContent = "Waiting room";
  const total = view.people.length + view.bots;

  const invite = el("section", "block");
  invite.append(el("span", "label", "Send this link to the other players"));
  invite.append(el("p", "link", inviteLink()));
  const two = el("div", "two");
  const manual = () => { shared = "Press and hold the link to copy it."; render(); };
  const copy = () => { try { navigator.clipboard.writeText(inviteLink()).then(() => { shared = "Copied."; render(); }, manual); } catch (e) { manual(); } };
  if (navigator.share) two.append(textButton("btn primary", "Share link", () => { navigator.share({ title: PAGE.name, text: "Join my game of " + PAGE.name, url: inviteLink() }).catch(() => {}); }));
  two.append(textButton("btn", "Copy link", copy));
  invite.append(two, el("p", "note", shared || "One link for everyone. Each person who opens it takes a place, until the cards are dealt."));
  main.append(invite);

  const who = el("section", "block tight");
  who.append(el("span", "label", total + (total === 1 ? " player" : " players") + " so far"));
  view.people.forEach((name, i) => {
    const row = el("div", "seat"), tags = [];
    if (i === view.you) tags.push("you");
    if (i === 0) tags.push("host");
    row.append(el("div", "who", name), el("div", "did dim", tags.join(", ")));
    who.append(row);
  });
  const agents = el("div", "field"); agents.style.paddingTop = "8px";
  agents.append(el("label", null, view.bots === 1 ? "1 agent" : view.bots + " agents"));
  if (view.host) agents.append(stepper(view.bots, 0, view.max_players - view.people.length, v => send({ op: "bots", bots: v })));
  who.append(agents);
  main.append(who);

  if (view.host) {
    actions.append(textButton("btn primary", total < view.min_players ? "Needs at least " + view.min_players + " players" : "Deal the cards to " + total + " players", () => send({ op: "start" }), total < view.min_players));
    actions.append(el("p", "note", "Deal once everyone is here. Nobody can take a place after that."));
  } else {
    actions.append(el("p", "wait", "Waiting for " + view.people[0] + " to deal…"));
  }
}

/* ---------- the page ---------- */
function render() {
  const main = document.getElementById("main"), actions = document.getElementById("actions");
  const top = main.scrollTop, scrolledUp = top + main.clientHeight < main.scrollHeight - 8;
  main.textContent = ""; actions.textContent = "";
  const status = document.getElementById("status");
  status.textContent = problem; status.className = "status" + (problem ? " warn" : "");
  document.getElementById("again").hidden = !GAME;

  if (!GAME) renderCreate(main, actions);
  else if (!KEY) { if (JOIN) renderJoin(main, actions); else actions.append(el("p", "wait", "This link is missing its key. Ask for the invitation link again.")); }
  else if (!view) {
    actions.append(el("p", "wait", problem ? "Could not load the game." : "Loading the game…"));
    if (problem) actions.append(textButton("btn", "Try again", () => { problem = ""; render(); refresh().then(schedulePoll); }));
  }
  else if (view.phase === "lobby") renderWaitingRoom(main, actions);
  else {
    document.getElementById("sub").textContent = PAGE.subtitle(view);
    PAGE.render(main, actions);
    // Leave someone who has scrolled up to watch the others where they are until it is their turn
    main.scrollTop = scrolledUp && PAGE.waiting(view) ? top : main.scrollHeight;
  }
  schedulePoll();
}

function startRoom(page) {
  PAGE = page;
  document.getElementById("title").textContent = page.name;
  for (const setting of page.settings || []) lobby.settings[setting.id] = setting.value;
  lobby.bots = Math.min(lobby.bots, page.maxPlayers - 1);
  // Put a person's own key in the address, so reloading or bookmarking brings back their place
  if (GAME && KEY && !params.get("k")) history.replaceState(null, "", memberUrl(GAME, KEY));
  if (GAME && KEY) rememberGame(GAME, KEY, page.kind);
  render();
  if (GAME && KEY) refresh().then(schedulePoll);
}
