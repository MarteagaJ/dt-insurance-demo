# ![Lakeside Mutual Logo](../../resources/logo-32x32.png) Lakeside Mutual: Customer Self-Service Frontend

The Customer Self-Service frontend allows users to register themselves, view their current insurance policy and change their address.

## Editor

To view and edit the source code, we recommend the cross-platform code editor [Visual Studio Code](https://code.visualstudio.com/). Other IDEs might work as well, but this application has only been tested with VS Code. The code that calls the backend APIs can be found in the source files in [src/api](src/api).

## Installation

The Customer Self-Service frontend is a [React](https://reactjs.org/) application and its dependencies are managed with an [npm package](https://www.npmjs.com/) as indicated by the `package.json` file. To get started, first install [Node.js](https://nodejs.org) (which includes npm) and then use npm to install the application's dependencies (which includes React):

1.  Install Node.js (see [https://nodejs.org](https://nodejs.org) for installation instructions)
2.  In the directory where this README is located, run `npm install` to install the application's dependencies into the local `node_modules` folder. Warnings about missing optional dependencies can safely be ignored.

Now you are ready to launch the Customer Self-Service frontend.

## Launch Application

First you need to start the [Customer Self-Service](../customer-self-service-backend) backend and the [Policy Management backend](../policy-management-backend), because the Customer Self-Service frontend depends on these two services. For instructions on how to start these two services, consult their respective README files.

Run the command `npm start` in order to launch the Customer Self-Service frontend. This will start a development server and automatically loads the application's home page (http://localhost:3000/ by default) in a new browser tab. By default, the application starts on port 3000. If this port is already used by a different application, you can change it in the `.env` file.

To discover the location of the backend services, these variables are used (see [env.defaults](env.defaults)). They can be overridden using environment variables. When running in production, the [React Env](https://github.com/andrewmclagan/react-env) be used to handle this. See the [Dockerfile](Dockerfile) and [entrypoint.sh](entrypoint.sh) for details.

To stop the application press `Ctrl+C` in the shell that was used to start the application and close the corresponding browser tab. Note that this only stops the Customer Self-Service frontend but not the Customer Self-Service backend or the Policy Management backend.

## Dynatrace demo extensions

### Configuration (relative API bases)

The app runs behind the [web-gateway](../web-gateway) (port 8000) and uses relative base URLs, so one image works behind any hostname. Defaults live in [env.defaults](env.defaults), a tracked copy of `.env` (the repo's `.gitignore` excludes `.env`, so run `cp env.defaults .env` for local development); at container start [entrypoint.sh](entrypoint.sh) (run from `/docker-entrypoint.d/`) writes `__ENV.js` from those defaults overlaid with `REACT_APP_*` container variables.

| Variable | Default | Purpose |
|---|---|---|
| `REACT_APP_CUSTOMER_SELF_SERVICE_BACKEND` | `/api/self-service` | Customer self-service backend |
| `REACT_APP_POLICY_MANAGEMENT_BACKEND` | `/api/policy` | Policy management backend |
| `REACT_APP_CUSTOMER_MANAGEMENT_BACKEND` | `/api/customer-management` | Chat (SockJS/STOMP at `<base>/ws`) and interaction log |
| `REACT_APP_API_BASE` | empty (same origin) | Prefix for `/api/quotes`, `/api/claims`, `/api/invoices`, `/api/payments`, `/api/flags` |
| `REACT_APP_FLAG_POLL_INTERVAL_SECONDS` | `15` | Poll interval for `frontend.jsErrors` |

Hypermedia links returned by the backends (e.g. `address.change`) are rebased onto the configured base (see `src/urls.js`). For `npm start`, the CRA dev server proxies `/api` to a gateway at `http://localhost:8000` (`proxy` in `package.json`). You can also set the variables to absolute URLs such as `http://localhost:8080`.

### New pages

* **Get a Quote** (`/quote`, works without logging in): `GET /api/quotes/estimate`, shows the monthly and annual premium and the rating factors.
* **Claims** (`/claims`): lists `GET /api/claims?customerId=` and files claims against one of the customer's policies with `POST /api/claims`, then shows the decision.
* **Billing** (`/billing`): lists `GET /api/invoices?customerId=` with their due date and status, and pays open or overdue
  invoices with `POST /api/payments` (`method: "card"`). Autopay invoices show "Autopay" and no Pay button until a failed
  collection makes them overdue.

Failed calls show a friendly error message.

### `frontend.jsErrors` problem pattern

`src/featureFlags.js` polls `GET /api/flags/frontend.jsErrors` and fails open (disabled when the flag service is unreachable). When the flag is enabled, `params.percent` % of interactions on the Quote and Claims pages throw an uncaught error asynchronously (for example `ClaimFormValidationError`, `QuoteCalculationError` or a real `TypeError`), so Dynatrace RUM records JavaScript errors while the page keeps working.

### Test ids (used by `browser-traffic`)

`nav-home`, `nav-policies`, `nav-quote`, `nav-claims`, `nav-billing`, `nav-profile`, `login-email`, `login-password`, `login-submit`, `quote-product` (select), `quote-age`, `quote-postal`, `quote-submit`, `quote-result`, `claim-policy` (select), `claim-type` (select), `claim-amount`, `claim-description` (textarea), `claim-submit`, `claim-result`, `billing-invoice-list`, `billing-pay-button`, `billing-result`. The `*-result` containers also show up on errors and carry `data-status="success|error"`. Extra ids: `quote-coverage`, `claim-incident-date`, `claim-list`, `billing-invoice`.

The signed-in customer is shown in `#lm-signed-in-user` (`data-testid="signed-in-user"`, `data-user-email`), which the
RUM capture rule turns into the session's user identifier ([RUM setup](../../deploy/dynatrace/rum/README.md#user-identifier)).

### Docker image

The build stage is `node:20-bookworm-slim` (react-scripts 5 uses webpack 5, so no OpenSSL workaround is needed) and the runtime is `nginx:1.27-alpine` with an SPA fallback, `/health` and port 80. The nginx master runs as root (image default, needed for port 80) and the workers run as `nginx`.
