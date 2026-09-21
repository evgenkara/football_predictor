(() => {
    const trigger = document.querySelector(
        "[data-global-search-trigger]"
    );

    const overlay = document.querySelector(
        "[data-global-search]"
    );

    if (!trigger || !overlay) {
        return;
    }

    const closeButton = overlay.querySelector(
        "[data-global-search-close]"
    );

    const input = overlay.querySelector(
        "[data-global-search-input]"
    );

    const results = overlay.querySelector(
        "[data-global-search-results]"
    );

    const endpoint = overlay.dataset.endpoint;
    const language = overlay.dataset.language || undefined;

    function i18n(key, fallback) {
        return overlay.dataset[key] || fallback;
    }

    let timer = null;
    let controller = null;


    function escapeHtml(value) {
        return String(value ?? "")
            .replaceAll("&", "&amp;")
            .replaceAll("<", "&lt;")
            .replaceAll(">", "&gt;")
            .replaceAll('"', "&quot;")
            .replaceAll("'", "&#039;");
    }


    function openSearch() {
        overlay.hidden = false;
        document.body.classList.add(
            "global-search-open"
        );

        setTimeout(
            () => input.focus(),
            20
        );
    }


    function closeSearch() {
        overlay.hidden = true;
        document.body.classList.remove(
            "global-search-open"
        );
    }


    function teamHtml(team) {
        const media = team.logo
            ? `
                <img
                    src="${escapeHtml(team.logo)}"
                    alt=""
                >
              `
            : `
                <span>
                    ${escapeHtml(
                        team.name.slice(0, 1)
                    )}
                </span>
              `;

        return `
            <a
                class="global-search-result"
                href="${escapeHtml(team.url)}"
            >
                <div class="global-search-result-logo">
                    ${media}
                </div>

                <div>
                    <strong>
                        ${escapeHtml(team.name)}
                    </strong>

                    <small>
                        ${escapeHtml(
                            team.country || i18n("i18nTeam", "Team")
                        )}
                    </small>
                </div>
            </a>
        `;
    }


    function matchHtml(match) {
        const kickoff = new Date(
            match.kickoff
        );

        return `
            <a
                class="global-search-result"
                href="${escapeHtml(match.url)}"
            >
                <div class="global-search-result-match-icon">
                    ⚽
                </div>

                <div>
                    <strong>
                        ${escapeHtml(match.home)}
                        —
                        ${escapeHtml(match.away)}
                    </strong>

                    <small>
                        ${escapeHtml(match.tournament)}
                        ·
                        ${kickoff.toLocaleDateString(language)}
                    </small>
                </div>
            </a>
        `;
    }


    function render(data) {
        const parts = [];

        if (data.teams.length) {
            parts.push(`
                <div class="global-search-group-title">
                    ${escapeHtml(i18n("i18nTeams", "Teams"))}
                </div>
            `);

            parts.push(
                data.teams
                    .map(teamHtml)
                    .join("")
            );
        }

        if (data.matches.length) {
            parts.push(`
                <div class="global-search-group-title">
                    ${escapeHtml(i18n("i18nMatches", "Matches"))}
                </div>
            `);

            parts.push(
                data.matches
                    .map(matchHtml)
                    .join("")
            );
        }

        if (!parts.length) {
            parts.push(`
                <div class="global-search-empty">
                    ${escapeHtml(i18n("i18nEmpty", "Nothing found"))}
                </div>
            `);
        }

        results.innerHTML = parts.join("");
    }


    async function search(query) {
        if (controller) {
            controller.abort();
        }

        controller = new AbortController();

        const url = new URL(
            endpoint,
            window.location.origin
        );

        url.searchParams.set(
            "q",
            query
        );

        try {
            const response = await fetch(
                url,
                {
                    signal:
                        controller.signal,
                    headers: {
                        "X-Requested-With":
                            "XMLHttpRequest",
                    },
                }
            );

            if (!response.ok) {
                throw new Error(
                    `HTTP ${response.status}`
                );
            }

            render(
                await response.json()
            );

        } catch (error) {
            if (
                error.name
                !== "AbortError"
            ) {
                results.innerHTML = `
                    <div class="global-search-empty">
                        ${escapeHtml(i18n("i18nError", "Search error"))}
                    </div>
                `;
            }
        }
    }


    input.addEventListener(
        "input",
        () => {
            const query = input.value.trim();

            clearTimeout(timer);

            if (query.length < 2) {
                results.innerHTML = `
                    <div class="global-search-empty">
                        ${escapeHtml(i18n("i18nMinChars", "Enter at least 2 characters"))}
                    </div>
                `;
                return;
            }

            timer = setTimeout(
                () => search(query),
                180
            );
        }
    );


    trigger.addEventListener(
        "click",
        openSearch
    );

    closeButton.addEventListener(
        "click",
        closeSearch
    );

    overlay.addEventListener(
        "click",
        (event) => {
            if (
                event.target
                === overlay
            ) {
                closeSearch();
            }
        }
    );

    document.addEventListener(
        "keydown",
        (event) => {
            if (
                event.key === "Escape"
                && !overlay.hidden
            ) {
                closeSearch();
            }
        }
    );
})();
