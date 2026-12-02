"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");

const leagueState = require("../static/web/home-leagues.js");


function memoryStorage(initial = {}) {
    const values = new Map(Object.entries(initial));

    return {
        getItem(key) {
            return values.has(key) ? values.get(key) : null;
        },
        setItem(key, value) {
            values.set(key, value);
        },
    };
}


test("favorite league IDs persist with the versioned key", () => {
    const storage = memoryStorage();
    leagueState.writeFavorites(storage, new Set(["42", "7"]));

    assert.equal(leagueState.STORAGE_KEY, "magicscore.favorite_leagues.v1");
    assert.deepEqual(Array.from(leagueState.readFavorites(storage)), ["42", "7"]);
});


test("first visit initializes the six defaults in product order", () => {
    const storage = memoryStorage();
    const defaults = ["40", "2", "212", "319", "294", "105"];

    const favorites = leagueState.loadFavorites(storage, defaults);

    assert.deepEqual(Array.from(favorites), defaults);
    assert.deepEqual(
        JSON.parse(storage.getItem(leagueState.STORAGE_KEY)),
        defaults
    );
});


test("existing preferences are preserved without injecting defaults", () => {
    const storage = memoryStorage({
        [leagueState.STORAGE_KEY]: JSON.stringify(["77", "40"]),
    });

    const favorites = leagueState.loadFavorites(
        storage,
        ["40", "2", "212", "319", "294", "105"]
    );

    assert.deepEqual(Array.from(favorites), ["77", "40"]);
});


test("an intentionally empty stored list remains empty", () => {
    const storage = memoryStorage({
        [leagueState.STORAGE_KEY]: "[]",
    });

    const favorites = leagueState.loadFavorites(
        storage,
        ["40", "2", "212", "319", "294", "105"]
    );

    assert.deepEqual(Array.from(favorites), []);
    assert.equal(storage.getItem(leagueState.STORAGE_KEY), "[]");
});


test("invalid and duplicate stored values are ignored", () => {
    const storage = memoryStorage({
        [leagueState.STORAGE_KEY]: JSON.stringify(["7", 7, "league", null]),
    });

    assert.deepEqual(Array.from(leagueState.readFavorites(storage)), ["7"]);
});


test("only favorite leagues are expanded in a fresh page state", () => {
    const expanded = leagueState.defaultExpanded(new Set(["7", "42"]));

    assert.equal(expanded.has("7"), true);
    assert.equal(expanded.has("42"), true);
    assert.equal(expanded.has("99"), false);
});


test("manual collapse changes the page state but not favorites", () => {
    const favorites = new Set(["7"]);
    const expanded = leagueState.defaultExpanded(favorites);

    leagueState.toggleExpanded(expanded, "7");

    assert.equal(expanded.has("7"), false);
    assert.equal(favorites.has("7"), true);
});


test("favorite toggle expands on add and collapses on remove", () => {
    const favorites = new Set();
    const expanded = new Set();

    leagueState.toggleFavorite(favorites, expanded, "7");
    assert.equal(favorites.has("7"), true);
    assert.equal(expanded.has("7"), true);

    leagueState.toggleFavorite(favorites, expanded, "7");
    assert.equal(favorites.has("7"), false);
    assert.equal(expanded.has("7"), false);
});


test("date or filter navigation restores favorite defaults", () => {
    const favorites = new Set(["7"]);
    const currentPage = leagueState.defaultExpanded(favorites);
    leagueState.toggleExpanded(currentPage, "99");

    const nextPage = leagueState.defaultExpanded(favorites);

    assert.deepEqual(Array.from(nextPage), ["7"]);
});


test("favorites sort first without duplication", () => {
    const ids = ["99", "40", "7", "2", "88"];
    const favorites = new Set(["7", "2", "40"]);
    const defaults = ["40", "2", "212", "319", "294", "105"];

    const ordered = leagueState.orderedTournamentIds(
        ids,
        favorites,
        defaults
    );

    assert.deepEqual(ordered, ["40", "2", "7", "99", "88"]);
    assert.equal(new Set(ordered).size, ordered.length);
});


test("favorite add and remove immediately update display order", () => {
    const ids = ["99", "40", "7", "42"];
    const defaults = ["40", "42"];
    const favorites = new Set(defaults);
    const expanded = leagueState.defaultExpanded(favorites);

    leagueState.toggleFavorite(favorites, expanded, "7");
    assert.deepEqual(
        leagueState.orderedTournamentIds(ids, favorites, defaults),
        ["40", "42", "7", "99"]
    );
    assert.equal(expanded.has("7"), true);

    leagueState.toggleFavorite(favorites, expanded, "40");
    assert.deepEqual(
        leagueState.orderedTournamentIds(ids, favorites, defaults),
        ["42", "7", "99", "40"]
    );
    assert.equal(expanded.has("40"), false);
});


test("a favorite absent today returns first and expanded on a future date", () => {
    const defaults = ["40", "2", "212", "319", "294", "105"];
    const storage = memoryStorage({
        [leagueState.STORAGE_KEY]: JSON.stringify(defaults),
    });
    const favorites = leagueState.loadFavorites(storage, defaults);

    const today = leagueState.orderedTournamentIds(
        ["99", "88"],
        favorites,
        defaults
    );
    assert.deepEqual(today, ["99", "88"]);
    assert.equal(today.includes("40"), false);

    const future = leagueState.orderedTournamentIds(
        ["99", "2", "40", "88"],
        favorites,
        defaults
    );
    const futureExpanded = leagueState.defaultExpanded(favorites);

    assert.deepEqual(future, ["40", "2", "99", "88"]);
    assert.equal(futureExpanded.has("40"), true);
    assert.deepEqual(Array.from(favorites), defaults);
});


test("matchday tabs filter only the existing SSR rows by status", () => {
    const rows = ["live", "upcoming", "finished", "live"];
    assert.deepEqual(rows.filter((status) =>
        leagueState.digestStateVisible(status, "all")), rows);
    assert.deepEqual(rows.filter((status) =>
        leagueState.digestStateVisible(status, "live")), ["live", "live"]);
    assert.deepEqual(rows.filter((status) =>
        leagueState.digestStateVisible(status, "finished")), ["finished"]);
    assert.deepEqual(rows.filter((status) =>
        leagueState.digestStateVisible(status, "upcoming")), ["upcoming"]);
});



test("calendar navigation carries a user selection without changing href", () => {
    const url = "https://magicscore.pro/tournaments/152/";
    assert.equal(leagueState.calendarDestination(url, "", "", url), null);
    const dated = new URL(leagueState.calendarDestination(
        url, "2026-12-01", "Europe/Kyiv", url
    ));
    assert.equal(dated.pathname, "/tournaments/152/");
    assert.equal(dated.searchParams.get("date"), "2026-12-01");
    assert.equal(dated.searchParams.get("timezone"), "Europe/Kyiv");
    const onlyTimezone = new URL(leagueState.calendarDestination(
        url, "", "America/Los_Angeles", url
    ));
    assert.equal(onlyTimezone.searchParams.has("date"), false);
    assert.equal(onlyTimezone.searchParams.get("timezone"), "America/Los_Angeles");
});
