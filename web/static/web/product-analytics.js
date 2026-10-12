(() => {
    "use strict";

    let pageEventSent = false;


    function track(
        eventName,
        parameters = {}
    ) {
        if (
            typeof window.magicscoreTrack
            !== "function"
        ) {
            return false;
        }

        return window.magicscoreTrack(
            eventName,
            parameters
        );
    }


    function sendPageEvent() {
        if (pageEventSent) {
            return;
        }

        const config =
            window
                .MAGICSCORE_ANALYTICS_PAGE_EVENT;

        if (
            !config
            || !config.name
        ) {
            return;
        }

        if (
            track(
                config.name,
                config.params || {}
            )
        ) {
            pageEventSent = true;
        }
    }


    sendPageEvent();

    document.addEventListener(
        "magicscore:analytics-ready",
        sendPageEvent
    );


    /*
     * Registration/login attempts.
     *
     * These are intentionally named
     * *_submit, not successful conversions.
     */
    document.addEventListener(
        "submit",
        (event) => {
            const path =
                window.location.pathname;

            if (
                path ===
                "/account/register/"
            ) {
                track(
                    "sign_up_submit",
                    {
                        surface: "web",
                    }
                );
            }

            if (
                path ===
                "/account/login/"
            ) {
                track(
                    "login_submit",
                    {
                        surface: "web",
                    }
                );
            }
        }
    );


    /*
     * Explicit future event hooks:
     *
     * data-analytics-event="..."
     */
    document.addEventListener(
        "click",
        (event) => {
            const element =
                event.target.closest(
                    "[data-analytics-event]"
                );

            if (element) {
                track(
                    element.dataset
                        .analyticsEvent,
                    {
                        surface:
                            element.dataset
                                .analyticsSurface
                            || "web",
                    }
                );

                return;
            }

            const premiumLink =
                event.target.closest(
                    ".premium-link"
                );

            if (premiumLink) {
                track(
                    "upgrade_click",
                    {
                        surface:
                            "header",
                    }
                );
            }
        }
    );
})();
