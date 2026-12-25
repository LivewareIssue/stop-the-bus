"use strict";
// Shared by the games of tricks, Trumps, Blob and German whist: comparing cards, and drawing a trick and a hand
// from the global `view`. Loaded after room.js.
const RANKS = ["2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A"];

function strength(code) { return RANKS.indexOf(parse(code).rank); }
function beats(card, best, trumps) {
  if (parse(card).suit === parse(best).suit) return strength(card) > strength(best);
  return parse(card).suit === trumps;
}
function bestPlay(plays, trumps) { return plays.reduce((best, play) => (beats(play.card, best.card, trumps) ? play : best)); }
function suitSpan(letter, cls) {
  const n = el("span", (cls || "") + (SUITS[letter][2] ? " red" : ""), SUITS[letter][0]);
  n.setAttribute("role", "img"); n.setAttribute("aria-label", SUITS[letter][1]);
  return n;
}
function cards(n) { return n + (n === 1 ? " card" : " cards"); }
function tricks(n) { return n + (n === 1 ? " trick" : " tricks"); }

function playedCards(plays, winner) {
  const row = el("div", "played");
  for (const play of plays) {
    const fig = el("figure", play.seat === winner ? "best" : "");
    fig.append(cardEl(play.card), el("figcaption", null, nameOf(play.seat)));
    row.append(fig);
  }
  return row;
}

// The cards played to this trick so far, any notes about it, and how the last one went
function trickBlock(notes = []) {
  const block = el("section", "block");
  block.append(el("span", "label", "This trick"));
  if (view.trick.length) block.append(playedCards(view.trick, bestPlay(view.trick, view.trumps).seat));
  else block.append(el("p", "note", nameOf(view.turn) + (view.turn === view.you ? " lead." : " leads.")));
  for (const note of notes) block.append(el("p", "note", note));
  if (view.last_trick) {
    const last = el("p", "note"); last.append("Last trick: ");
    view.last_trick.plays.forEach((play, i) => { if (i) last.append(" "); last.append(chip(play.card)); });
    last.append(", won by " + nameOf(view.last_trick.winner) + ".");
    block.append(last);
  }
  return block;
}

// Your hand. When you are choosing a card, the ones you may play can be tapped
function handCards(choosing) {
  const row = el("div", "cards hand-wide");
  view.hand.forEach(c => {
    const ok = choosing && view.legal.includes(c);
    row.append(cardEl(c, ok ? () => act({ type: "play", card: c }) : null, (choosing && !ok ? "dim" : "") + (c === view.drawn ? " new" : "")));
  });
  return row;
}
function faceDownCards(n) {
  const row = el("div", "cards hand-wide");
  for (let i = 0; i < n; i++) {
    const c = el("div", "card face-down");
    c.setAttribute("role", "img"); c.setAttribute("aria-label", "A card you may not look at");
    row.append(c);
  }
  return row;
}
function followNote() {
  const led = view.trick.length ? parse(view.trick[0].card).suit : null;
  const mustFollow = led && view.legal.every(c => parse(c).suit === led);
  return mustFollow ? "Tap a card. You have to follow " + SUITS[led][1] + "." : "Tap any card in your hand.";
}
