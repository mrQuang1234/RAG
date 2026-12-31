const path = require('path');
const express = require('express');
const dotenv = require('dotenv');

dotenv.config({ path: path.join(__dirname, '.env') });

const { config, validateConfig } = require('./utils/config');
const logger = require('./utils/logger');
const { sanitizeError, ValidationError } = require('./utils/errors');
const { chat } = require('./threadAPI');
const { withTimeout } = require('./utils/retry');
const { replaceS3UrisInMarkdown } = require('./utils/s3Presign');

try {
  validateConfig();
  logger.info('Configuration validated successfully', {
    environment: config.server.environment,
    port: config.server.port,
    isLambda: config.server.isLambda
  });
} catch (error) {
  logger.error('Configuration validation failed', { error: sanitizeError(error) });
  throw error;
}

const app = express();

app.disable('x-powered-by');

// Request logging
app.use((req, res, next) => {
  const startTime = Date.now();
  if (config.logging.enableRequestLogging) {
    logger.debug('Incoming request', { method: req.method, path: req.path });
  }
  res.on('finish', () => {
    logger.info('Request completed', {
      method: req.method,
      path: req.path,
      status: res.statusCode,
      duration: `${Date.now() - startTime}ms`
    });
  });
  next();
});

// Body parsing
app.use((req, res, next) => {
  if (req.is('application/json') && Buffer.isBuffer(req.body)) {
    try {
      req.body = JSON.parse(req.body.toString());
    } catch {
      return res.status(400).json({ error: 'Invalid JSON in request body' });
    }
  }
  next();
});
app.use(express.json({ limit: '1mb' }));

// ---------------------------------------------------------------------------
// Health check
// ---------------------------------------------------------------------------
app.get('/health', (_req, res) => {
  res.json({ status: 'healthy', timestamp: new Date().toISOString(), version: '2.0.0' });
});

// ---------------------------------------------------------------------------
// POST /chat
// Body: { userId, message, organizationId? }
// Returns: { threadId, runId, message }
// ---------------------------------------------------------------------------
app.post('/chat', async (req, res) => {
  const { userId, message, organizationId } = req.body || {};

  if (!userId || typeof userId !== 'string' || !userId.trim()) {
    return res.status(400).json({ error: 'userId is required' });
  }
  if (!message || typeof message !== 'string' || !message.trim()) {
    return res.status(400).json({ error: 'message is required' });
  }
  if (message.length > 10000) {
    return res.status(400).json({ error: 'message exceeds 10 000 character limit' });
  }

  logger.info('Chat request', { userId, messageLength: message.length });

  try {
    const result = await withTimeout(
      () => chat(userId.trim(), message.trim(), organizationId || null),
      150000,
      'chat'
    );

    // Replace any S3 URIs in the response with pre-signed URLs (1-hour expiry)
    result.message = await replaceS3UrisInMarkdown(result.message, 3600);

    return res.json(result);
    // Response shape: { threadId, message, feedbackUrls }
    // feedbackUrls example:
    //   { "user_feedback": "https://api.smith.langchain.com/api/v1/feedback/tokens/<id>" }
    // Frontend: POST that URL with { score: 1, comment: "..." } to submit 👍/👎
  } catch (error) {
    const err = sanitizeError(error instanceof Error ? error : new Error(String(error)));
    logger.error('Chat error', { error: err, userId });

    if (error instanceof ValidationError) {
      return res.status(400).json({ error: err.message });
    }
    if (error.statusCode === 429) {
      return res.status(429).json({ error: 'Too many requests — please retry shortly' });
    }
    return res.status(500).json({ error: 'Failed to process chat request' });
  }
});

// ---------------------------------------------------------------------------
// NOTE: Feedback submission
// The frontend receives pre-signed LangSmith URLs in the `feedbackUrls` field
// of the /chat response.  Call those URLs directly to submit 👍/👎 + comment:
//
//   POST {feedbackUrls.user_feedback}
//   { "score": 1, "value": 1, "comment": "helpful!" }
//
// No Lambda endpoint is needed for feedback — LangGraph returns the tokens.
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// 404 / global error handlers
// ---------------------------------------------------------------------------
app.use((req, res) => {
  res.status(404).json({ error: 'Not found' });
});

app.use((error, req, res, _next) => {
  logger.error('Unhandled error', { error: sanitizeError(error), method: req.method, path: req.path });
  if (!res.headersSent) {
    res.status(500).json({ error: 'Internal server error' });
  }
});

// ---------------------------------------------------------------------------
// Local server startup
// ---------------------------------------------------------------------------
if (!config.server.isLambda) {
  const server = app.listen(config.server.port, () => {
    logger.info('API server started', {
      port: config.server.port,
      url: `http://localhost:${config.server.port}`
    });
  });

  const shutdown = (signal) => {
    logger.info(`Received ${signal}, shutting down gracefully`);
    server.close(() => { logger.info('Server closed'); process.exit(0); });
    setTimeout(() => { logger.error('Forced shutdown after timeout'); process.exit(1); }, 10000);
  };

  process.on('SIGTERM', () => shutdown('SIGTERM'));
  process.on('SIGINT', () => shutdown('SIGINT'));

  process.on('uncaughtException', (error) => {
    logger.error('Uncaught exception', { error: sanitizeError(error) });
    process.exit(1);
  });

  process.on('unhandledRejection', (reason) => {
    logger.error('Unhandled promise rejection', {
      reason: reason instanceof Error ? sanitizeError(reason) : reason
    });
  });
}

// ---------------------------------------------------------------------------
// Lambda handler
// ---------------------------------------------------------------------------
if (config.server.isLambda) {
  const serverlessExpress = require('@vendia/serverless-express');
  const serverlessApp = serverlessExpress({ app });

  exports.handler = async (event, context) => {
    logger.info('Lambda invocation', {
      requestId: context.requestId,
      path: event.path,
      method: event.httpMethod
    });
    try {
      return await serverlessApp(event, context);
    } catch (error) {
      logger.error('Lambda handler error', { error: sanitizeError(error) });
      throw error;
    }
  };
} else {
  module.exports = { app };
}
