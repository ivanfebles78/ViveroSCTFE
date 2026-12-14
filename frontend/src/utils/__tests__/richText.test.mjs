// Tests del formato en línea del mensaje del aviso (negrita/subrayado por partes).
import { test } from "node:test";
import assert from "node:assert/strict";
import { tokenizeRich, wrapSelection } from "../richText.js";

test("texto sin marcadores: un solo segmento sin estilo", () => {
  assert.deepEqual(tokenizeRich("hola mundo"), [
    { text: "hola mundo", bold: false, underline: false },
  ]);
});

test("negrita solo en una parte", () => {
  assert.deepEqual(tokenizeRich("a **b** c"), [
    { text: "a ", bold: false, underline: false },
    { text: "b", bold: true, underline: false },
    { text: " c", bold: false, underline: false },
  ]);
});

test("subrayado solo en una parte", () => {
  assert.deepEqual(tokenizeRich("x __y__ z"), [
    { text: "x ", bold: false, underline: false },
    { text: "y", bold: false, underline: true },
    { text: " z", bold: false, underline: false },
  ]);
});

test("combinación negrita + subrayado", () => {
  assert.deepEqual(tokenizeRich("**__ambos__**"), [
    { text: "ambos", bold: true, underline: true },
  ]);
});

test("marcador sin cerrar: el resto queda con el estilo (sin romper)", () => {
  assert.deepEqual(tokenizeRich("hola **negrita"), [
    { text: "hola ", bold: false, underline: false },
    { text: "negrita", bold: true, underline: false },
  ]);
});

test("conserva saltos de línea en el texto", () => {
  assert.deepEqual(tokenizeRich("l1\nl2"), [
    { text: "l1\nl2", bold: false, underline: false },
  ]);
});

test("wrapSelection envuelve el rango seleccionado", () => {
  const r = wrapSelection("hola mundo", 5, 10, "**");
  assert.equal(r.text, "hola **mundo**");
  assert.equal(r.text.slice(r.selStart, r.selEnd), "mundo");
});

test("wrapSelection sin selección inserta un marcador con texto de ejemplo", () => {
  const r = wrapSelection("abc", 3, 3, "__");
  assert.equal(r.text, "abc__texto__");
  assert.equal(r.text.slice(r.selStart, r.selEnd), "texto");
});
