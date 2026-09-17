(function () {
    "use strict";

    const FAVORITES_KEY = "magicscore.favoriteLeagues.v2";
    const COLLAPSED_KEY = "magicscore.collapsedLeagues.v3";

    function loadSet(key) {
        try {
            const value = localStorage.getItem(key);

            if (value === null) {
                return null;
            }

            return new Set(
                JSON.parse(value).map(String)
            );
        } catch (error) {
            console.warn(
                "Magicscore localStorage read failed:",
                key,
                error
            );

            return null;
        }
    }

    function saveSet(key, values) {
        try {
            localStorage.setItem(
                key,
                JSON.stringify(
                    Array.from(values)
                )
            );
        } catch (error) {
            console.warn(
                "Magicscore localStorage write failed:",
                key,
                error
            );
        }
    }

    function init() {
        const container = document.querySelector(
            ".matches-column"
        );

        if (!container) {
            console.warn(
                "Magicscore spoilers: .matches-column not found"
            );
            return;
        }

        const sections = Array.from(
            container.querySelectorAll(
                ".league-spoiler"
            )
        );

        if (!sections.length) {
            console.warn(
                "Magicscore spoilers: no league sections found"
            );
            return;
        }

        let favorites = loadSet(
            FAVORITES_KEY
        );

        if (favorites === null) {
            favorites = new Set(
                sections
                    .filter(
                        section =>
                            section.dataset
                                .defaultFavorite === "1"
                    )
                    .map(
                        section =>
                            String(
                                section.dataset
                                    .tournamentId
                            )
                    )
            );
        }

        let collapsed = loadSet(
            COLLAPSED_KEY
        );

        if (collapsed === null) {
            collapsed = new Set(
                sections
                    .filter(section => {
                        const id = String(
                            section.dataset
                                .tournamentId
                        );

                        return !favorites.has(id);
                    })
                    .map(
                        section =>
                            String(
                                section.dataset
                                    .tournamentId
                            )
                    )
            );
        }

        function applyState(section) {
            const id = String(
                section.dataset.tournamentId
            );

            const isFavorite =
                favorites.has(id);

            const isCollapsed =
                collapsed.has(id);

            section.classList.toggle(
                "is-favorite",
                isFavorite
            );

            section.classList.toggle(
                "is-collapsed",
                isCollapsed
            );

            const header =
                section.querySelector(
                    ".league-group-header"
                );

            if (header) {
                header.setAttribute(
                    "aria-expanded",
                    isCollapsed
                        ? "false"
                        : "true"
                );
            }

            const star =
                section.querySelector(
                    "[data-favorite-toggle]"
                );

            if (star) {
                star.textContent =
                    isFavorite ? "★" : "☆";

                star.setAttribute(
                    "aria-pressed",
                    isFavorite
                        ? "true"
                        : "false"
                );
            }
        }

        function toggleSection(section) {
            const id = String(
                section.dataset.tournamentId
            );

            if (collapsed.has(id)) {
                collapsed.delete(id);
            } else {
                collapsed.add(id);
            }

            saveSet(
                COLLAPSED_KEY,
                collapsed
            );

            applyState(section);
        }

        function removeLabels() {
            container
                .querySelectorAll(
                    ".league-segment-label"
                )
                .forEach(
                    element =>
                        element.remove()
                );
        }

        function makeLabel(
            title,
            cssClass
        ) {
            const element =
                document.createElement("div");

            element.className =
                "league-segment-label "
                + cssClass;

            element.textContent = title;

            return element;
        }

        function reorder() {
            removeLabels();

            const fav = [];
            const other = [];

            sections.forEach(section => {
                applyState(section);

                const id = String(
                    section.dataset.tournamentId
                );

                if (favorites.has(id)) {
                    fav.push(section);
                } else {
                    other.push(section);
                }
            });

            fav.forEach(
                section =>
                    container.appendChild(
                        section
                    )
            );

            other.forEach(
                section =>
                    container.appendChild(
                        section
                    )
            );

            if (fav.length) {
                container.insertBefore(
                    makeLabel(
                        "★ ИЗБРАННЫЕ ЛИГИ",
                        "favorites"
                    ),
                    fav[0]
                );
            }

            if (other.length) {
                container.insertBefore(
                    makeLabel(
                        "ВСЕ ТУРНИРЫ",
                        "all"
                    ),
                    other[0]
                );
            }
        }

        sections.forEach(section => {
            const header =
                section.querySelector(
                    ".league-group-header"
                );

            const star =
                section.querySelector(
                    "[data-favorite-toggle]"
                );

            if (header) {
                header.addEventListener(
                    "click",
                    function (event) {
                        if (
                            event.target.closest(
                                "[data-favorite-toggle]"
                            )
                        ) {
                            return;
                        }

                        toggleSection(section);
                    }
                );

                header.addEventListener(
                    "keydown",
                    function (event) {
                        if (
                            event.key !== "Enter"
                            && event.key !== " "
                        ) {
                            return;
                        }

                        if (
                            event.target.closest(
                                "[data-favorite-toggle]"
                            )
                        ) {
                            return;
                        }

                        event.preventDefault();

                        toggleSection(section);
                    }
                );
            }

            if (star) {
                star.addEventListener(
                    "click",
                    function (event) {
                        event.preventDefault();
                        event.stopPropagation();

                        const id = String(
                            section.dataset
                                .tournamentId
                        );

                        if (
                            favorites.has(id)
                        ) {
                            favorites.delete(id);
                        } else {
                            favorites.add(id);

                            // Adding to favourites
                            // opens the league.
                            collapsed.delete(id);
                        }

                        saveSet(
                            FAVORITES_KEY,
                            favorites
                        );

                        saveSet(
                            COLLAPSED_KEY,
                            collapsed
                        );

                        reorder();
                    }
                );
            }
        });

        reorder();

        window.MagicscoreLeagueSpoilers = {
            ready: true,
            sections: sections.length,
        };

        console.log(
            "Magicscore league spoilers ready:",
            sections.length
        );
    }

    if (
        document.readyState === "loading"
    ) {
        document.addEventListener(
            "DOMContentLoaded",
            init
        );
    } else {
        init();
    }
})();
