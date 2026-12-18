const nconf = require('nconf')
const path = require('path')
const stompit = require('stompit')
const protoLoader = require('@grpc/proto-loader')
const grpc = require('@grpc/grpc-js')
const DataManager = require('./lib/data-manager')
const ReportGenerator = require('./lib/report-generator')
const FeatureFlags = require('./lib/feature-flags')
const logger = require('./lib/logger')

nconf
  .argv()
  .env({ lowerCase: true, separator: '_' })
  .file({ file: path.join(__dirname, 'config.json') })

const CRASH_FLAG = 'risk.processCrash'
const RECONNECT_INITIAL_DELAY_MS = 1000
const RECONNECT_MAX_DELAY_MS = 30000

/*
The handleMessage() function gets called whenever a new PolicyEvent message is available
on the message queue. Each message is then persisted with the data manager.
*/
function handleMessage(client, dataManager, error, message) {
  if (error) {
    logger.error(`Subscription error: ${error.message || error}`)
    return
  }

  message.readString('utf8', (error, string) => {
    if (error) {
      logger.error(`Failed to read message: ${error.message || error}`)
      return
    }

    let event
    try {
      event = JSON.parse(string)
    } catch (parseError) {
      logger.error(`Discarding a message that is not valid JSON: ${parseError.message}`)
      client.ack(message)
      return
    }

    logger.info(
      `An event has been consumed: kind=${event.kind} policyId=${
        (event.policy && event.policy.policyId) || event.policyId || 'n/a'
      } customerId=${(event.customer && event.customer.customerId) || 'n/a'}`
    )
    logger.debug(JSON.stringify(event))
    dataManager.addEvent(event)
    dataManager
      .save()
      .then(() => {
        client.ack(message)
      })
      .catch((error) => {
        logger.error(`Failed to persist an event: ${error.message || error}`)
      })
  })
}

/*
The consumeEvents() function consumes PolicyEvent messages from the message queue when
they become available. Each event is then persisted with the data manager.
The connection is retried with exponential backoff, so the server keeps running while
ActiveMQ (embedded in policy-management-backend) is not ready yet or restarts.
*/
function consumeEvents(dataManager) {
  const mqConfig = nconf.get('activemq')
  const connectOptions = {
    host: mqConfig.host,
    port: Number(mqConfig.port),
    connectHeaders: {
      host: '/',
      login: mqConfig.username,
      passcode: mqConfig.password,
      'heart-beat': '5000,5000',
    },
  }
  const subscribeHeaders = {
    destination: `/queue/${mqConfig.queuename || mqConfig.queueName}`,
    ack: 'client-individual',
  }

  // Consecutive failures; reset once a connection has been stable for a while.
  let failures = 0
  let attempt = 0

  const connect = () => {
    attempt += 1
    let retryScheduled = false
    let currentClient = null
    let stableTimer = null

    const scheduleReconnect = (reason) => {
      if (retryScheduled) {
        return
      }
      retryScheduled = true
      failures += 1
      if (stableTimer) {
        clearTimeout(stableTimer)
        stableTimer = null
      }
      if (currentClient) {
        try {
          currentClient.destroy()
        } catch (e) {
          // ignore
        }
      }
      const delay = Math.min(RECONNECT_MAX_DELAY_MS, RECONNECT_INITIAL_DELAY_MS * 2 ** Math.min(failures - 1, 5))
      logger.warn(`ActiveMQ at ${mqConfig.host}:${mqConfig.port} is not available (${reason}); reconnecting in ${delay} ms`)
      setTimeout(connect, delay)
    }

    logger.info(`Connecting to ActiveMQ at ${mqConfig.host}:${mqConfig.port} as ${mqConfig.username} (attempt ${attempt})`)
    try {
      currentClient = stompit.connect(connectOptions, (error, client) => {
        if (error) {
          scheduleReconnect(error.message || String(error))
          return
        }
        attempt = 0
        currentClient = client
        stableTimer = setTimeout(() => {
          failures = 0
        }, RECONNECT_MAX_DELAY_MS)
        stableTimer.unref()
        client.on('error', (clientError) => scheduleReconnect(clientError.message || String(clientError)))
        client.on('end', () => scheduleReconnect('connection ended'))
        logger.info(`Connected to ActiveMQ, consuming PolicyEvent messages from ${subscribeHeaders.destination}`)
        client.subscribe(subscribeHeaders, (subscribeError, message) =>
          handleMessage(client, dataManager, subscribeError, message)
        )
      })
      if (currentClient && typeof currentClient.on === 'function') {
        // Errors before the CONNECTED frame (e.g. ECONNREFUSED, ENOTFOUND) must never crash the process.
        currentClient.on('error', (clientError) => scheduleReconnect(clientError.message || String(clientError)))
      }
    } catch (error) {
      scheduleReconnect(error.message || String(error))
    }
  }

  connect()
}

/*
The handleClientRequest() function gets called whenever a request from the Risk Management Client
is received. It then generates a customer data report and sends it back to the client.
 */
function handleClientRequest(dataManager, call, callback) {
  try {
    logger.info('Received request from Risk Management Client.')

    let i = 0
    let theInterval = setInterval(() => {
      if (i > 100) {
        const reportGenerator = new ReportGenerator(dataManager.data)
        const csv = reportGenerator.generateCSV()
        const report = { csv }
        call.write({ report })
        call.end()
        logger.info('Sent response to Risk Management Client.')
        clearInterval(theInterval)
      } else {
        const progress = i
        call.write({ progress })
      }
      i += 1
    }, 20)
  } catch (error) {
    logger.error(`Failed to handle a client request: ${error.message || error}`)
    callback(null, { csv: '' })
  }
}

/*
The startGRPCServer() function starts the gRPC server which listens for
requests from the Risk Management Client.
 */
function startGRPCServer(dataManager) {
  const grpcConfig = nconf.get('grpc')
  const PROTO_PATH = path.join(__dirname, '/riskmanagement.proto')
  const packageDefinition = protoLoader.loadSync(PROTO_PATH)
  const proto = grpc.loadPackageDefinition(packageDefinition).riskmanagement
  const server = new grpc.Server()
  const requestHandler = handleClientRequest.bind(null, dataManager)
  server.addService(proto.RiskManagement.service, {
    trigger: requestHandler,
  })
  server.bindAsync(`${grpcConfig.host}:${grpcConfig.port}`, grpc.ServerCredentials.createInsecure(), (error) => {
    if (error) {
      logger.error(`Failed to start the gRPC server on ${grpcConfig.host}:${grpcConfig.port}: ${error.message}`)
      process.exit(1)
    }
    // Since @grpc/grpc-js 1.10 bindAsync() starts the server; server.start() is deprecated.
    logger.info(`Listening for requests from Risk Management Client on ${grpcConfig.host}:${grpcConfig.port}`)
  })
  return server
}

/*
Problem pattern risk.processCrash (docs/ARCHITECTURE.md section 5.3): while the flag is enabled the
process exits with code 1 every intervalSeconds seconds, so the container is restarted.
*/
function watchCrashFlag(flags) {
  let crashTimer = null
  flags.onChange((key, state) => {
    if (key !== CRASH_FLAG) {
      return
    }
    if (crashTimer) {
      clearTimeout(crashTimer)
      crashTimer = null
    }
    if (!state.enabled) {
      logger.info(`Problem pattern ${CRASH_FLAG} disarmed`)
      return
    }
    const seconds = Math.max(1, flags.intParam(CRASH_FLAG, 'intervalSeconds', 60))
    logger.warn(`problem pattern ${CRASH_FLAG} active: the process will exit in ${seconds} s (feature_flag.key=${CRASH_FLAG})`)
    crashTimer = setTimeout(() => {
      logger.error(
        `Fatal error: simulated crash of the risk management server (feature_flag.key=${CRASH_FLAG}); exiting with code 1`
      )
      process.exit(1)
    }, seconds * 1000)
  })
}

function installShutdownHandlers(server) {
  let shuttingDown = false
  const shutdown = (signal) => {
    if (shuttingDown) {
      return
    }
    shuttingDown = true
    logger.info(`Received ${signal}, shutting down`)
    server.tryShutdown(() => {
      require('./otel')
        .shutdown()
        .finally(() => process.exit(0))
    })
    setTimeout(() => process.exit(0), 5000).unref()
  }
  process.on('SIGTERM', () => shutdown('SIGTERM'))
  process.on('SIGINT', () => shutdown('SIGINT'))
}

process.on('unhandledRejection', (err) => {
  logger.error(`Unhandled promise rejection: ${err && err.stack ? err.stack : err}`)
})

const dataManager = new DataManager()
const flags = new FeatureFlags()
watchCrashFlag(flags)
flags.start()
consumeEvents(dataManager)
const server = startGRPCServer(dataManager)
installShutdownHandlers(server)
