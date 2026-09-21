(() => {
    "use strict";

    const STORAGE_KEY =
        "magicscore.analytics_consent.v1";

    const banner =
        document.querySelector(
            "[data-analytics-consent]"
        );

    const settingsButton =
        document.querySelector(
            "[data-analytics-settings]"
        );

    const acceptButton =
        document.querySelector(
            "[data-analytics-accept]"
        );

    const denyButton =
        document.querySelector(
            "[data-analytics-deny]"
        );

    const measurementId =
        window.MAGICSCORE_GA_ID || "";

    if (!measurementId) {
        return;
    }


    window.dataLayer =
        window.dataLayer || [];

    window.gtag = function () {
        window.dataLayer.push(arguments);
    };


    /*
     * Advanced Consent Mode:
     * Google tag loads immediately,
     * but analytics/ad storage stays denied
     * until explicit user consent.
     */
    window.gtag(
        "consent",
        "default",
        {
            analytics_storage: "denied",
            ad_storage: "denied",
            ad_user_data: "denied",
            ad_personalization: "denied",
            security_storage: "granted",
            wait_for_update: 500,
        }
    );


    function readChoice() {
        try {
            return localStorage.getItem(
                STORAGE_KEY
            );
        } catch (_) {
            return null;
        }
    }


    function storeChoice(value) {
        try {
            localStorage.setItem(
                STORAGE_KEY,
                value
            );
        } catch (_) {
            // Storage may be unavailable.
        }
    }


    function showBanner() {
        if (banner) {
            banner.hidden = false;
        }
    }


    function hideBanner() {
        if (banner) {
            banner.hidden = true;
        }
    }


    function showSettings() {
        if (settingsButton) {
            settingsButton.hidden = false;
        }
    }


    function updateConsent(value) {
        const granted =
            value === "granted";

        window.gtag(
            "consent",
            "update",
            {
                analytics_storage:
                    granted
                        ? "granted"
                        : "denied",

                ad_storage:
                    "denied",

                ad_user_data:
                    "denied",

                ad_personalization:
                    "denied",
            }
        );
    }


    /*
     * Load Google tag immediately.
     * Consent defaults above are already denied.
     */
    const script =
        document.createElement(
            "script"
        );

    script.async = true;

    script.src =
        "https://www.googletagmanager.com/" +
        "gtag/js?id=" +
        encodeURIComponent(
            measurementId
        );

    document.head.appendChild(
        script
    );


    window.gtag(
        "js",
        new Date()
    );

    window.gtag(
        "config",
        measurementId,
        {
            send_page_view: true,

            allow_google_signals:
                false,

            allow_ad_personalization_signals:
                false,
        }
    );


    const choice = readChoice();

    if (choice === "granted") {
        updateConsent("granted");
        showSettings();

    } else if (choice === "denied") {
        updateConsent("denied");
        showSettings();

    } else {
        showBanner();
    }


    if (acceptButton) {
        acceptButton.addEventListener(
            "click",
            () => {
                storeChoice(
                    "granted"
                );

                updateConsent(
                    "granted"
                );

                hideBanner();
                showSettings();
            }
        );
    }


    if (denyButton) {
        denyButton.addEventListener(
            "click",
            () => {
                storeChoice(
                    "denied"
                );

                updateConsent(
                    "denied"
                );

                hideBanner();
                showSettings();
            }
        );
    }


    if (settingsButton) {
        settingsButton.addEventListener(
            "click",
            showBanner
        );
    }


    window.magicscoreTrack =
        function (
            eventName,
            parameters = {}
        ) {
            if (
                readChoice()
                !== "granted"
            ) {
                return;
            }

            window.gtag(
                "event",
                eventName,
                parameters
            );
        };
})();
