"use strict";
// Shared by the Blob game and the Blob score tracker: the order of the hands, the choices for a new
// game, the number keys and the scoreboard. Loaded after room.js and tricks.js.
//
// A finished hand is { cards, trumps, bids, won }, with one bid and one number of tricks for each
// player. The order of the hands is the same as in blob.py.
const HAND_SIZES = [7, 6, 5, 4, 3, 2, 1, 2, 3, 4, 5, 6, 7];
const TRUMP_ORDER = ["H", "C", "D", "S", null];
const BLOB_SETTINGS = [
  { id: "back_up", label: "Hands", value: true, options: [["7-1-7", true], ["7-1", false]] },
  { id: "random_trumps", label: "Trumps", value: false, options: [["In order", false], ["Random", true]] },
  { id: "no_trumps", label: "No trumps hands", value: true, options: [["Off", false], ["On", true]] },
  { id: "blind", label: "Blind on", value: [4], options: [["3 cards", 3], ["4 cards", 4]] },
];

// `rules` is anything with the game's hand_sizes and which of them are blind
function handTitle(index, rules) {
  const size = rules.hand_sizes[index], special = size === 1 ? ", on your head" : rules.blind.includes(size) ? ", blind" : "";
  return "Hand " + (index + 1) + " of " + rules.hand_sizes.length + ": " + cards(size) + special;
}
function blobsText(n) { return n === 0 ? "no blobs" : n + (n === 1 ? " blob" : " blobs"); }
function blobTotals(players, hands) {
  return Array.from({ length: players }, (_, i) => hands.reduce((sum, h) => sum + Math.abs(h.bids[i] - h.won[i]), 0));
}

// What the bids add up to once everyone has bid. They never come to exactly the number of tricks
function bidsText(total, size) {
  return total > size ? "Fighting for them: " + (total - size) + " over" : "Losing them: " + (size - total) + " under";
}

// The line above the table: which hand it is, and what is trumps, or null for no trumps
function handLine(index, trumps, rules) {
  const line = el("p", "bus trumps-line"), right = el("span");
  if (trumps) right.append("Trumps ", suitSpan(trumps, "suit-big")); else right.append("No trumps");
  line.append(el("span", null, handTitle(index, rules)), right);
  return line;
}

// Keys for a number from 0 to `top`. The dealer has one bid blocked
function numberKeys(top, blocked, onTap) {
  const keys = el("div", "numbers");
  for (let n = 0; n <= top; n++) keys.append(textButton("key", String(n), () => onTap(n), n === blocked));
  return keys;
}

// Every finished hand and the running total. With onPick, tapping a hand opens it for changes
function scoreboard(title, names, hands, onPick) {
  const block = el("section", "block tight"), wrap = el("div", "score-wrap"), table = el("table", "scores");
  const totals = blobTotals(names.length, hands), fewest = Math.min(...totals);
  const row = (parent, first, cells, cls) => {
    const tr = el("tr", cls), th = el("th"); th.scope = "row"; th.append(first); tr.append(th);
    cells.forEach(cell => tr.append(cell)); parent.append(tr);
  };
  const head = el("thead"), body = el("tbody"), foot = el("tfoot");
  row(head, "Hand", names.map(name => { const th = el("th", null, name); th.scope = "col"; return th; }));
  hands.forEach((hand, index) => {
    const about = el("span"); about.append(String(hand.cards), hand.trumps ? suitSpan(hand.trumps) : el("small", null, "NT"));
    let first = about;
    if (onPick) { first = button("hand-key", () => onPick(index)); first.append(about); first.setAttribute("aria-label", "Change hand " + (index + 1)); }
    row(body, first, names.map((_, i) => {
      const n = Math.abs(hand.bids[i] - hand.won[i]), td = el("td", n ? "blobbed" : "clean", n ? String(n) : "✓");
      td.append(el("small", null, hand.bids[i] + "→" + hand.won[i]));
      return td;
    }));
  });
  row(foot, "Blobs", totals.map(n => el("td", hands.length && n === fewest ? "ahead" : "", String(n))));
  table.append(head, body, foot); wrap.append(table);
  block.append(el("span", "label", title), wrap);
  block.append(el("p", "note", hands.length ? "Big number: blobs. Small: bid → tricks won. Fewest blobs wins." + (onPick ? " Tap a hand to change it." : "") : "Fewest blobs wins. Finished hands will show here."));
  return block;
}

// Who has the fewest blobs, in words. `name` turns a player's number into what to call them
function winnersText(winners, name) {
  const names = winners.map(name);
  if (names.length > 1) return names.slice(0, -1).join(", ") + " and " + names[names.length - 1] + " share the win.";
  return names[0] === "You" ? "You win the game!" : names[0] + " wins the game.";
}
