# Magicscore Web Architecture

## Scope

FP-009 establishes the first Magicscore Web presentation client. It provides a
responsive application shell, reusable visual and page-state foundations, and
a browser-side connection to the existing REST API. It intentionally does not
implement match lists, match details, statistics views, or prediction views.

## Technology

The initial client uses the Django capabilities already in the project:

- Django templates for the initial HTML shell;
- Django staticfiles for local assets;
- modern, mobile-first CSS with custom properties;
- vanilla JavaScript ES modules; and
- the browser Fetch API.

There is no Node runtime, package manager, bundler, or third-party UI framework.
This keeps the foundation deployable with the current Django stack and avoids a
build pipeline before product interactions require one. The REST boundary is
independent of this choice, so a richer client can replace the shell later
without changing the public API contract.

## Data and service boundary

```text
Browser
  ↓
Web HTML / CSS / JavaScript
  ↓
/api/v1/
  ↓
application and domain layers
```

The Django `webapp` view renders a static template only. It does not import or
query football models, prediction models, provider clients, or application
query services, and it does not make an HTTP request back to Django. Browser
modules request football-facing data through same-origin `/api/v1/` endpoints.

The Web client never contacts API-Football, SofaScore, OddsPapi, Telegram, or a
database. It contains no provider credentials, secrets, or environment values.

## Directory structure

```text
webapp/
├── apps.py
├── urls.py
├── views.py
├── templates/webapp/
│   ├── base.html
│   └── app.html
└── static/webapp/
    ├── css/app.css
    └── js/
        ├── api.js
        ├── app.js
        └── ui.js
```

`base.html` owns the document foundation and local static asset loading.
`app.html` owns the semantic application shell. `api.js` owns the versioned
same-origin HTTP boundary, `ui.js` owns lightweight status helpers, and `app.js`
coordinates startup.

## API client and startup health

The REST client builds URLs below `/api/v1/`, sends same-origin JSON GET
requests, rejects paths outside that boundary, checks HTTP status, validates
JSON, supplies structured `ApiError` values, and applies an abortable timeout.
It never hardcodes a hostname.

At startup, `app.js` makes one request to `/api/v1/health/`. A response with
`status == "ok"` marks the compact indicator online. Unexpected or failed
responses mark it degraded or offline without replacing or blocking the page
shell. FP-009 does not poll.

## Design tokens and responsive layout

Semantic CSS custom properties define background and surface roles, text,
borders, accents, feedback colors, spacing, radii, shadows, and maximum content
width. Current color values form a restrained dark sports-dashboard baseline;
they are implementation defaults, not finalized Magicscore brand standards.

The layout starts with small screens: compact header, touch-sized controls,
bottom navigation support, safe-area padding, and no separate mobile markup. At
tablet and desktop widths, primary navigation moves into the header and content
is centered within a maximum width. Media queries progressively enhance the
same semantic HTML.

## State and accessibility foundation

The shell includes reusable loading, error, and empty panels. `ui.js` exposes a
small state switcher so future screens share the same behavior without creating
a component framework. Health and loading messages use live regions, errors use
an alert role, focus is visible, landmarks and navigation are semantic, and
motion is reduced when the user requests it. State meaning is communicated by
text as well as color.

Future security hardening can add a project-wide Content Security Policy once
deployment requirements are defined. The current Web foundation avoids inline
JavaScript and external assets, which makes that migration straightforward.
