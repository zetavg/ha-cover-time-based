/**
 * wait_for_confirmation (switch-mode blocking relay calls) UI.
 *
 * The toggle renders ONLY for switch mode (mirroring how send_endpoint_stop
 * renders only for pulse mode, and relay_reports_off only for toggle modes).
 *
 * Run: npm run test:fe -- tests/frontend/wait_for_confirmation.test.mjs
 */

import { test, expect, afterEach, vi } from "vitest";
import { makeHass } from "./helpers/hass.mjs";
import { mountCard, defineHaStubs } from "./helpers/mount.mjs";

defineHaStubs();
let card;
afterEach(() => {
  vi.restoreAllMocks();
  card?.remove();
  card = null;
});

const WAIT_FOR_CONFIRMATION_LABEL = "Wait for confirmation";

const switchCfg = (over = {}) => ({
  control_mode: "switch",
  open_switch_entity_id: "switch.o",
  close_switch_entity_id: "switch.c",
  ...over,
});

const pulseCfg = (over = {}) => ({
  control_mode: "pulse",
  open_switch_entity_id: "switch.o",
  close_switch_entity_id: "switch.c",
  stop_switch_entity_id: "switch.s",
  ...over,
});

const toggleCfg = (over = {}) => ({
  control_mode: "toggle",
  open_switch_entity_id: "switch.o",
  close_switch_entity_id: "switch.c",
  ...over,
});

const toggleOppositeCfg = (over = {}) => ({
  control_mode: "toggle_opposite",
  open_switch_entity_id: "switch.o",
  close_switch_entity_id: "switch.c",
  ...over,
});

const wrappedCfg = (over = {}) => ({
  control_mode: "wrapped",
  cover_entity_id: "cover.real",
  ...over,
});

function hasWaitForConfirmationToggle(card) {
  const labels = [...card.shadowRoot.querySelectorAll(".toggle-label")];
  return labels.some(
    (el) => el.textContent.trim() === WAIT_FOR_CONFIRMATION_LABEL,
  );
}

// ---------------------------------------------------------------------------
// The toggle renders only for switch mode
// ---------------------------------------------------------------------------

test("wait_for_confirmation toggle renders for switch mode (default off)", async () => {
  card = await mountCard(makeHass(), {
    selectedEntity: "cover.x",
    config: switchCfg(),
    activeTab: "device",
  });
  expect(hasWaitForConfirmationToggle(card)).toBe(true);
});

test("wait_for_confirmation toggle still renders for switch mode when stored true", async () => {
  card = await mountCard(makeHass(), {
    selectedEntity: "cover.x",
    config: switchCfg({ wait_for_confirmation: true }),
    activeTab: "device",
  });
  expect(hasWaitForConfirmationToggle(card)).toBe(true);
});

test("wait_for_confirmation toggle does NOT render for pulse mode", async () => {
  card = await mountCard(makeHass(), {
    selectedEntity: "cover.x",
    config: pulseCfg(),
    activeTab: "device",
  });
  expect(hasWaitForConfirmationToggle(card)).toBe(false);
});

test("wait_for_confirmation toggle does NOT render for toggle mode", async () => {
  card = await mountCard(makeHass(), {
    selectedEntity: "cover.x",
    config: toggleCfg(),
    activeTab: "device",
  });
  expect(hasWaitForConfirmationToggle(card)).toBe(false);
});

test("wait_for_confirmation toggle does NOT render for toggle_opposite mode", async () => {
  card = await mountCard(makeHass(), {
    selectedEntity: "cover.x",
    config: toggleOppositeCfg(),
    activeTab: "device",
  });
  expect(hasWaitForConfirmationToggle(card)).toBe(false);
});

test("wait_for_confirmation toggle does NOT render for wrapped mode", async () => {
  card = await mountCard(makeHass(), {
    selectedEntity: "cover.x",
    config: wrappedCfg(),
    activeTab: "device",
  });
  expect(hasWaitForConfirmationToggle(card)).toBe(false);
});

// ---------------------------------------------------------------------------
// Toggling writes the value back into local config (autosave payload)
// ---------------------------------------------------------------------------

test("checking the toggle updates local config", async () => {
  card = await mountCard(makeHass(), {
    selectedEntity: "cover.x",
    config: switchCfg(),
    activeTab: "device",
  });

  const labels = [...card.shadowRoot.querySelectorAll(".toggle-with-help")];
  const row = labels.find(
    (el) => el.querySelector(".toggle-label")?.textContent.trim() ===
      WAIT_FOR_CONFIRMATION_LABEL,
  );
  const toggle = row.querySelector("ha-switch");
  toggle.checked = true;
  toggle.dispatchEvent(new Event("change"));

  expect(card._config.wait_for_confirmation).toBe(true);
});
