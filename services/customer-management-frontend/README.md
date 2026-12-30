# ![Lakeside Mutual Logo](../../resources/logo-32x32.png) Lakeside Mutual: Customer Management Frontend

The Customer Management frontend allows Customer-Service operators to interact with customers and help them resolve issues related to
Lakeside Mutual's insurance products.

## Editor

To view and edit the source code, we recommend the cross-platform code editor [Visual Studio Code](https://code.visualstudio.com/). Other IDEs might work as well, but this application has only been tested with VS Code. The code that calls the backend APIs can be found in the source files in [src/redux-rest-easy](src/redux-rest-easy).

## Installation

The Customer Management frontend is a [React](https://reactjs.org/) application and its dependencies are managed with an [npm package](https://www.npmjs.com/) as indicated by the `package.json` file. To get started, first install [Node.js](https://nodejs.org) (which includes npm) and then use npm to install the application's dependencies (which includes React):

1.  Install Node.js (see [https://nodejs.org](https://nodejs.org) for installation instructions)
2.  In the directory where this README is located, run `npm install` to install the application's dependencies into the local `node_modules` folder. Warnings about missing optional dependencies can safely be ignored.

Now you are ready to launch the Customer Management frontend.

## Launch Application

First you need to start the Customer Management backend and the Customer Self-Service backend, because the Customer Management frontend depends on these two services. For instructions on how to start these two services, consult their respective README files.

Run the command `npm start` in order to launch the Customer Management frontend. This will start a development server and automatically loads the application's home page (http://localhost:3020/ by default) in a new browser tab. By default, the application starts on port 3020. If this port is already used by a different application, you can change it in the `.env` file.

To discover the location of the backend services, these variables are used (see [env.defaults](env.defaults)). They can be overridden using environment variables. When running in production, [React Env](https://github.com/andrewmclagan/react-env) can be used to handle this. See the [Dockerfile](Dockerfile) and [entrypoint.sh](entrypoint.sh) for details.

To stop the application press `Ctrl+C` in the shell that was used to start the application and close the corresponding browser tab. Note that this only stops the Customer Management frontend but not the Customer Self-Service backend or the Customer Management backend.

## Dynatrace demo extensions

The app runs behind the [web-gateway](../web-gateway) (port 8001) and uses relative base URLs. Defaults live in [env.defaults](env.defaults), a tracked copy of `.env` (the repo's `.gitignore` excludes `.env`, so run `cp env.defaults .env` for local development); at container start [entrypoint.sh](entrypoint.sh) (run from `/docker-entrypoint.d/`) writes `__ENV.js` from those defaults overlaid with `REACT_APP_*` container variables.

| Variable | Default | Purpose |
|---|---|---|
| `REACT_APP_CUSTOMER_SELF_SERVICE_BACKEND` | `/api/self-service` | Customer self-service backend (login, create customer) |
| `REACT_APP_CUSTOMER_MANAGEMENT_BACKEND` | `/api/customer-management` | Customer management API plus notifications and chat over SockJS/STOMP at `<base>/ws` (made absolute in `src/urls.js`; the gateway upgrades the WebSocket) |
| `REACT_APP_POLICY_MANAGEMENT_FRONTEND` | `:8002` | Link to the underwriter console. `:PORT` means the gateway layout: on a host-routed name without a port (`agents.<domain>`) the link goes to `underwriting.<domain>` on the same port, otherwise to this page's host on PORT. Set a full URL when the consoles use other hostnames. |

For `npm start`, the CRA dev server proxies `/api` to a gateway at `http://localhost:8000`. Absolute URLs (for example `http://localhost:8100`) also work.

**Staff sign-in** (`/signin`): "Sign in" picks one of the 8 demo agents in `src/staff.js` (no password; the roster must
match `load-generator/*/demo_users.py`, which CI checks). The menu then shows the agent in `#lm-signed-in-user` with
`data-user-email`, which the RUM capture rule turns into the session's user identifier
([RUM setup](../../deploy/dynatrace/rum/README.md#user-identifier)).

Test ids for `browser-traffic`: `customer-search` (search input), `customer-row` (each row of the customer table),
`nav-signin`, `staff-select`, `staff-signin`, `staff-signout` and `signed-in-user`.

Docker: the build stage is `node:20-bookworm-slim` (webpack 5, no OpenSSL workaround) and the runtime is `nginx:1.27-alpine` with an SPA fallback, `/health` and port 80. The nginx master runs as root (needed for port 80) and the workers run as `nginx`.
