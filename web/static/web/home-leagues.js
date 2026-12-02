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
                .filter((id) => /^\d+$/.test(id) && Number(id) > 0 && Number(id) < 2147483648)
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

    function syncFavoritesCookie(document, favorites) {
        if (!document || typeof document.cookie !== "string") return false;
        const encoded = encodeURIComponent(JSON.stringify(Array.from(favorites)));
        try {
            document.cookie = STORAGE_KEY + "=" + encoded
                + "; Path=/; Max-Age=31536000; SameSite=Lax";
            return document.cookie.split(";").some(
                (part) => part.trim() === STORAGE_KEY + "=" + encoded
            );
        } catch (error) {
            return false;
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

    function digestStateVisible(rowState, filter) {
        return filter === "all" || rowState === filter;
    }

    // Keep hrefs canonical. Only a real, unmodified click on a tournament
    // carries a user's calendar selection; neither SSR nor JS rewrites hrefs.
    function calendarDestination(href, date, timezone, base) {
        if (!date && !timezone) return null;
        const url = new URL(href, base);
        if (date) url.searchParams.set("date", date);
        if (timezone) url.searchParams.set("timezone", timezone);
        return url.href;
    }

    function init(document, storage) {
        // One country catalog for both layouts. CSS keeps it visible on
        // desktop; the mobile toggle is wired only when JavaScript is ready.
        const catalogShell = document.querySelector("[data-catalog-shell]");
        const catalogToggle = catalogShell?.querySelector("[data-catalog-toggle]");
        if (catalogShell && catalogToggle) {
            catalogShell.classList.add("is-ready");
            catalogToggle.addEventListener("click", () => {
                const open = catalogShell.classList.toggle("is-open");
                catalogToggle.setAttribute("aria-expanded", String(open));
            });
        }
        const sections = Array.from(document.querySelectorAll("[data-league-section]"));
        const home = document.querySelector("[data-default-favorite-league-ids]");
        if (home) {
            document.querySelectorAll("[data-calendar-tournament]").forEach(link => {
                link.addEventListener("click", event => {
                    if (event.defaultPrevented || event.button !== 0 ||
                        event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
                    const target = calendarDestination(link.href, home.dataset.calendarDate,
                        home.dataset.calendarTimezone, document.defaultView.location.href);
                    if (target) {
                        event.preventDefault();
                        document.defaultView.location.assign(target);
                    }
                });
            });
        }
        const defaultIds = normalizeIds(
            (home?.dataset.defaultFavoriteLeagueIds || "").split(",")
        );
        const favorites = loadFavorites(storage, defaultIds);
        // Mirror existing browser preferences before server-side filtering.
        const serverIds = normalizeIds(
            (home?.dataset.serverFavoriteLeagueIds || "").split(",")
        );
        const preferredIds = Array.from(favorites);
        const outOfSync = JSON.stringify(serverIds) !== JSON.stringify(preferredIds);
        const cookieSynced = syncFavoritesCookie(document, favorites);
        if (outOfSync && cookieSynced && document.defaultView?.location?.reload) {
            document.defaultView.location.reload();
            return;
        }
        const expanded = (home?.dataset.liveOnly === "true"
                          || home?.dataset.tournamentPage === "true")
            ? new Set(sections.map((section) => String(section.dataset.tournamentId)))
            : defaultExpanded(favorites);
        const lists = Array.from(document.querySelectorAll("[data-tournament-list]"));
        const originalRows = new Map();

        lists.forEach((list) => {
            originalRows.set(
                list,
                Array.from(list.children).filter(
                    (row) => row.matches("[data-tournament-row]")
                )
            );
        });

        function reorder() {
            lists.forEach((list) => {
                const rows = originalRows.get(list) || [];
                const byId = new Map(
                    rows.map((row) => [String(row.dataset.tournamentId), row])
                );
                const orderedIds = orderedTournamentIds(
                    rows.map((row) => row.dataset.tournamentId),
                    favorites,
                    defaultIds
                );

                orderedIds.forEach((id) => list.appendChild(byId.get(id)));
            });
        }

        function render(section) {
            const id = String(section.dataset.tournamentId);
            const isExpanded = expanded.has(id);
            const isFavorite = favorites.has(id);
            const toggle = section.querySelector("[data-league-toggle]");
            const favorite = section.querySelector("[data-league-favorite]");
            const content = document.getElementById(toggle.getAttribute("aria-controls"));

            section.classList.toggle("is-collapsed", !isExpanded);
            toggle.setAttribute("aria-expanded", String(isExpanded));

            if (content) content.hidden = !isExpanded;

            if (favorite) {
                favorite.classList.toggle("is-favorite", isFavorite);
                favorite.setAttribute("aria-pressed", String(isFavorite));
                favorite.setAttribute(
                    "aria-label",
                    isFavorite ? favorite.dataset.labelRemove : favorite.dataset.labelAdd
                );
                favorite.querySelector("span").textContent = isFavorite ? "★" : "☆";
            }
        }

        sections.forEach((section) => {
            const id = String(section.dataset.tournamentId);
            const toggle = section.querySelector("[data-league-toggle]");
            const favorite = section.querySelector("[data-league-favorite]");

            if (!toggle || !favorite) return;

            render(section);

            toggle.addEventListener("click", () => {
                toggleExpanded(expanded, id);
                render(section);
            });

            favorite.addEventListener("click", (event) => {
                event.stopPropagation();

                toggleFavorite(favorites, expanded, id);

                writeFavorites(storage, favorites);
                syncFavoritesCookie(document, favorites);
                render(section);
                reorder();
                document.defaultView?.location?.reload?.();
            });
        });

        document.querySelectorAll("[data-catalog-favorite]").forEach((button) => {
            const id = String(button.dataset.catalogFavorite);
            const selected = favorites.has(id);
            button.setAttribute("aria-pressed", String(selected));
            button.textContent = selected ? "★" : "☆";
            button.setAttribute(
                "aria-label",
                selected ? button.dataset.labelRemove : button.dataset.labelAdd
            );
            button.addEventListener("click", () => {
                if (favorites.has(id)) favorites.delete(id);
                else favorites.add(id);
                writeFavorites(storage, favorites);
                syncFavoritesCookie(document, favorites);
                document.defaultView?.location?.reload?.();
            });
        });

        // Selection tabs filter only the SSR-rendered daily digest;
        // no provider HTTP, new match queries, or hidden model analytics.
        const digestRows = Array.from(
            document.querySelectorAll("[data-digest-state]")
        );
        const digestButtons = Array.from(
            document.querySelectorAll("[data-digest-filter]")
        );
        const digestEmpty = document.querySelector("[data-digest-empty]");
        digestButtons.forEach((button) => {
            button.addEventListener("click", () => {
                const state = button.dataset.digestFilter;
                if (!["all", "live", "upcoming", "finished"].includes(state)) {
                    return;
                }
                digestButtons.forEach((item) => {
                    const active = item === button;
                    item.classList.toggle("is-active", active);
                    item.setAttribute("aria-pressed", String(active));
                });
                let visible = 0;
                digestRows.forEach((row) => {
                    row.hidden = !digestStateVisible(row.dataset.digestState, state);
                    if (!row.hidden) visible += 1;
                });
                if (digestEmpty) digestEmpty.hidden = visible !== 0;
            });
        });

        const chooseTournament = document.querySelector("[data-show-catalog]");
        if (chooseTournament && catalogShell && catalogToggle) {
            chooseTournament.addEventListener("click", () => {
                catalogShell.classList.add("is-open");
                catalogToggle.setAttribute("aria-expanded", "true");
                const firstCountry = catalogShell.querySelector(".p2-country");
                if (firstCountry) firstCountry.open = true;
                catalogShell.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
            });
        }
        reorder();
    }

    return {
        STORAGE_KEY,
        calendarDestination,
        defaultExpanded,
        digestStateVisible,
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

