(function (root, factory) {
    "use strict";

    const api = factory();

    if (typeof module === "object" && module.exports) {
        module.exports = api;
    }

    if (root && root.document) {
        api.init(root.document, root.localStorage);
    }
})(typeof window !== "undefined" ? window : null, function () {
    "use strict";

    const STORAGE_KEY = "magicscore.favorite_leagues.v1";

    function normalizeIds(value) {
        if (!Array.isArray(value)) return [];

        return Array.from(new Set(
            value
                .map(String)
                .filter((id) => /^\d+$/.test(id))
        ));
    }

    function readFavorites(storage) {
        try {
            const stored = storage.getItem(STORAGE_KEY);
            return new Set(normalizeIds(JSON.parse(stored || "[]")));
        } catch (error) {
            return new Set();
        }
    }

    function loadFavorites(storage, defaultIds) {
        const defaults = normalizeIds(defaultIds);

        try {
            if (storage.getItem(STORAGE_KEY) !== null) {
                return readFavorites(storage);
            }
        } catch (error) {
            return new Set(defaults);
        }

        const favorites = new Set(defaults);
        writeFavorites(storage, favorites);
        return favorites;
    }

    function writeFavorites(storage, favorites) {
        try {
            storage.setItem(
                STORAGE_KEY,
                JSON.stringify(Array.from(favorites))
            );
        } catch (error) {
            // League controls remain usable when storage is unavailable.
        }
    }

    function defaultExpanded(favorites) {
        return new Set(favorites);
    }

    function toggleExpanded(expanded, id) {
        const normalizedId = String(id);

        if (expanded.has(normalizedId)) expanded.delete(normalizedId);
        else expanded.add(normalizedId);

        return expanded;
    }

    function toggleFavorite(favorites, expanded, id) {
        const normalizedId = String(id);

        if (favorites.has(normalizedId)) {
            favorites.delete(normalizedId);
            expanded.delete(normalizedId);
        } else {
            favorites.add(normalizedId);
            expanded.add(normalizedId);
        }
    }

    function orderedTournamentIds(ids, favorites, defaultIds) {
        const source = normalizeIds(ids);
        const defaults = normalizeIds(defaultIds);
        const favoriteOrder = Array.from(favorites);
        const originalRank = new Map(
            source.map((id, index) => [id, index])
        );
        const defaultRank = new Map(
            defaults.map((id, index) => [id, index])
        );
        const favoriteRank = new Map(
            favoriteOrder.map((id, index) => [id, index])
        );

        return source.slice().sort((left, right) => {
            const leftFavorite = favorites.has(left);
            const rightFavorite = favorites.has(right);

            if (leftFavorite !== rightFavorite) {
                return leftFavorite ? -1 : 1;
            }

            if (leftFavorite) {
                const leftDefault = defaultRank.has(left);
                const rightDefault = defaultRank.has(right);

                if (leftDefault !== rightDefault) {
                    return leftDefault ? -1 : 1;
                }

                if (leftDefault) {
                    return defaultRank.get(left) - defaultRank.get(right);
                }

                return favoriteRank.get(left) - favoriteRank.get(right);
            }

            return originalRank.get(left) - originalRank.get(right);
        });
    }

    function init(document, storage) {
        const home = document.querySelector("[data-default-favorite-league-ids]");
        if (!home) return;
        const defaultIds = normalizeIds((home.dataset.defaultFavoriteLeagueIds || "").split(","));
        const serverIds = normalizeIds((home.dataset.selectedFavoriteLeagueIds || "").split(","));
        const favorites = loadFavorites(storage, defaultIds);
        const view = document.defaultView;
        const isTournament = home.dataset.tournamentPage === "true";
        const isLive = home.dataset.liveOnly === "true";
        const sections = Array.from(document.querySelectorAll("[data-league-section]"));
        const expanded = (isTournament || isLive)
            ? new Set(sections.map(section => String(section.dataset.tournamentId)))
            : defaultExpanded(favorites);

        function writeCookie() {
            try {
                document.cookie = STORAGE_KEY + "=" +
                    encodeURIComponent(JSON.stringify(Array.from(favorites))) +
                    "; Path=/; Max-Age=31536000; SameSite=Lax";
            } catch (_) { /* Storage restrictions must not break match cards. */ }
        }

        // A returning visitor's old localStorage favorites may predate the
        // server-side cookie. Sync once so the first rendered feed is correct.
        writeCookie();
        if (!isTournament && !isLive &&
            serverIds.join(",") !== Array.from(favorites).join(",")) {
            try {
                const key = "magicscore.favorite_leagues.sync.v1";
                if (view && view.sessionStorage.getItem(key) !== view.location.pathname + view.location.search) {
                    view.sessionStorage.setItem(key, view.location.pathname + view.location.search);
                    view.location.reload();
                    return;
                }
            } catch (_) { /* Use server-rendered defaults if sessionStorage fails. */ }
        }

        const lists = Array.from(document.querySelectorAll("[data-tournament-list]"));
        const originalRows = new Map();
        lists.forEach(list => {
            originalRows.set(list, Array.from(list.children)
                .filter(row => row.matches("[data-tournament-row]")));
        });

        function reorder() {
            lists.forEach(list => {
                const rows = originalRows.get(list) || [];
                const byId = new Map(rows.map(row => [String(row.dataset.tournamentId), row]));
                const ids = orderedTournamentIds(
                    rows.map(row => row.dataset.tournamentId), favorites, defaultIds
                );
                ids.forEach(id => list.appendChild(byId.get(id)));
            });
        }

        function render(section) {
            const id = String(section.dataset.tournamentId);
            const isExpanded = expanded.has(id);
            const toggle = section.querySelector("[data-league-toggle]");
            if (!toggle) return;
            const content = document.getElementById(toggle.getAttribute("aria-controls"));
            section.classList.toggle("is-collapsed", !isExpanded);
            toggle.setAttribute("aria-expanded", String(isExpanded));
            if (content) content.hidden = !isExpanded;
        }

        function updateFavorites() {
            document.querySelectorAll("[data-league-favorite], [data-catalog-favorite]")
                .forEach(button => {
                    const id = String(button.dataset.tournamentId ||
                        button.closest("[data-tournament-id]")?.dataset.tournamentId || "");
                    if (!id) return;
                    const active = favorites.has(id);
                    button.classList.toggle("is-favorite", active);
                    button.setAttribute("aria-pressed", String(active));
                    const add = button.dataset.labelAdd || "Add to favorites";
                    const remove = button.dataset.labelRemove || "Remove from favorites";
                    button.setAttribute("aria-label", active ? remove : add);
                    const icon = button.querySelector("span");
                    if (icon) icon.textContent = active ? "★" : "☆";
                    else button.textContent = active ? "★" : "☆";
                });
        }

        function changeFavorite(id) {
            if (!/^\d+$/.test(String(id))) return;
            if (!favorites.has(id) && favorites.size >= 48) return;
            toggleFavorite(favorites, expanded, id);
            writeFavorites(storage, favorites);
            writeCookie();
            updateFavorites();
            sections.forEach(render);
            reorder();
            if (!isLive && !isTournament && view) {
                // A changed set of leagues needs new server-side match hydration.
                view.location.reload();
            }
        }

        sections.forEach(section => {
            const id = String(section.dataset.tournamentId);
            const toggle = section.querySelector("[data-league-toggle]");
            if (toggle) {
                toggle.addEventListener("click", () => {
                    toggleExpanded(expanded, id);
                    render(section);
                });
            }
            render(section);
        });

        document.addEventListener("click", event => {
            const button = event.target.closest("[data-league-favorite], [data-catalog-favorite]");
            if (!button) return;
            event.preventDefault();
            event.stopPropagation();
            const id = String(button.dataset.tournamentId ||
                button.closest("[data-tournament-id]")?.dataset.tournamentId || "");
            changeFavorite(id);
        });

        const responses = new Map();
        document.querySelectorAll("[data-catalog-country]").forEach(details => {
            details.addEventListener("toggle", async () => {
                if (!details.open || details.dataset.loaded === "true") return;
                const container = details.querySelector("[data-catalog-items]");
                const root = details.closest("[data-competition-catalog]");
                const endpoint = root?.dataset.catalogEndpoint;
                const country = details.dataset.catalogCountry;
                if (!container || !endpoint || !country) return;
                container.textContent = "…";
                try {
                    if (!responses.has(country)) {
                        responses.set(country, fetch(
                            endpoint + "?country=" + encodeURIComponent(country),
                            {credentials: "same-origin", headers: {"Accept": "application/json"}}
                        ).then(response => {
                            if (!response.ok) throw new Error("Catalog unavailable");
                            return response.json();
                        }).catch(error => {
                            responses.delete(country);
                            throw error;
                        }));
                    }
                    const data = await responses.get(country);
                    container.replaceChildren();
                    (data.tournaments || []).forEach(tournament => {
                        if (!/^\/tournaments\/\d+\/$/.test(tournament.url)) return;
                        const row = document.createElement("div");
                        row.className = "ms-catalog-tournament";
                        const link = document.createElement("a");
                        link.href = tournament.url;
                        link.textContent = tournament.name;
                        const star = document.createElement("button");
                        star.type = "button";
                        star.className = "ms-catalog-favorite";
                        star.dataset.catalogFavorite = "";
                        star.dataset.tournamentId = String(tournament.id);
                        star.dataset.labelAdd = document.querySelector("[data-league-favorite]")?.dataset.labelAdd || "Add to favorites";
                        star.dataset.labelRemove = document.querySelector("[data-league-favorite]")?.dataset.labelRemove || "Remove from favorites";
                        star.setAttribute("aria-pressed", "false");
                        star.textContent = "☆";
                        row.append(link, star);
                        container.appendChild(row);
                    });
                    details.dataset.loaded = "true";
                    updateFavorites();
                } catch (_) {
                    container.textContent = "Could not load competitions. Close and reopen to retry.";
                }
            });
        });

        reorder();
        updateFavorites();
    }

    return {
        STORAGE_KEY,
        defaultExpanded,
        init,
        loadFavorites,
        normalizeIds,
        orderedTournamentIds,
        readFavorites,
        toggleExpanded,
        toggleFavorite,
        writeFavorites,
    };
});
