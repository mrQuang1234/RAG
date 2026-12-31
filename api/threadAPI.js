/**
 * Thread API — LangGraph conversation management.
 *
 * Feedback design
 * ---------------
 * We pass `feedback_keys` in every run request.  LangGraph emits a `feedback`
 * SSE event carrying pre-signed LangSmith URLs — one per key.  The Lambda
 * returns these URLs to the frontend, which calls them directly to submit
 * thumbs-up / thumbs-down + comment.  No intermediate Lambda endpoint is needed.
 *
 * Reference: https://docs.langchain.com/langsmith/agent-server-feedback
 *
 * Public API
 * ----------
 *  chat(userId, message, organizationId?)
 *    → { threadId, message, feedbackUrls }
 *    feedbackUrls = { user_feedback: "https://api.smith.langchain.com/api/v1/feedback/tokens/..." }
 */

const { DynamoDBClient } = require('@aws-sdk/client-dynamodb');
const { DynamoDBDocumentClient, QueryCommand, PutCommand } = require('@aws-sdk/lib-dynamodb');
const axios = require('axios');

const { config } = require('./utils/config');
const logger = require('./utils/logger');
const { post } = require('./utils/httpClient');
const { APIError, DatabaseError, ValidationError } = require('./utils/errors');
const {
  validateThreadOptions,
  validateUserMessage,
  validateThreadId,
  validateUserId,
  sanitizeInput
} = require('./utils/validation');

// DynamoDB client
const dynamoClient = new DynamoDBClient({ region: config.dynamodb.region, maxAttempts: 3 });
const docClient = DynamoDBDocumentClient.from(dynamoClient, {
  marshallOptions: { removeUndefinedValues: true, convertClassInstanceToMap: true }
});

// ---------------------------------------------------------------------------
// LangGraph thread helpers
// ---------------------------------------------------------------------------

/**
 * Create a new LangGraph conversation thread.
 * @param {Object} [options]
 * @returns {Promise<Object>}
 */
async function createThread(options = {}) {
  try {
    validateThreadOptions(options);
    const body = {
      metadata: options.metadata || {},
      if_exists: options.if_exists || 'raise',
      ...(options.thread_id && { thread_id: options.thread_id }),
      ...(options.ttl && { ttl: options.ttl })
    };
    logger.info('Creating thread', { options: body });
    const response = await post(`${config.api.baseUrl}/threads`, body);
    logger.info('Thread created', { threadId: response.thread_id });
    return response;
  } catch (error) {
    logger.logError(error, { operation: 'createThread' });
    throw error;
  }
}

// ---------------------------------------------------------------------------
// Run with streaming + feedback_keys
// ---------------------------------------------------------------------------

/**
 * Stream a LangGraph run and collect both the final response and the
 * LangSmith pre-signed feedback URLs in a single request.
 *
 * LangGraph emits two relevant SSE event types:
 *   event: feedback  → { user_feedback: "https://api.smith.langchain.com/api/v1/feedback/tokens/<id>" }
 *   event: values    → the full graph state after each super-step (last one = final answer)
 *
 * @param {string}      threadId
 * @param {string}      userMessage
 * @param {string|null} organizationId
 * @returns {Promise<{ state: Object, feedbackUrls: Object|null }>}
 */
async function runWithFeedback(threadId, userMessage, organizationId) {
  validateThreadId(threadId);
  validateUserMessage(userMessage);

  const body = {
    assistant_id: config.api.assistantId,
    input: {
      messages: [{ content: sanitizeInput(userMessage), type: 'human' }],
      ...(organizationId && { organizationId })
    },
    // values  — full state after each node; we capture the last one as the answer
    // updates — not needed, but values is sufficient
    stream_mode: ['values'],
    // LangGraph will emit a `feedback` SSE event with pre-signed LangSmith URLs
    feedback_keys: ['user_feedback']
  };

  logger.info('Starting streamed run', { threadId, messageLength: body.input.messages[0].content.length });

  const response = await axios.post(
    `${config.api.baseUrl}/threads/${threadId}/runs/stream`,
    body,
    {
      headers: {
        'Content-Type': 'application/json',
        'Accept': 'text/event-stream'
      },
      responseType: 'stream',
      timeout: config.api.timeout
    }
  );

  return new Promise((resolve, reject) => {
    let feedbackUrls = null;
    let finalState = null;
    let buffer = '';
    let currentEventType = null;

    response.data.on('data', (chunk) => {
      buffer += chunk.toString();

      // SSE lines end with \n; split on double-newline to get full events
      const parts = buffer.split('\n');
      buffer = parts.pop(); // keep any incomplete line for next chunk

      for (const line of parts) {
        const trimmed = line.trim();
        if (!trimmed) {
          currentEventType = null; // blank line resets event type
          continue;
        }

        if (trimmed.startsWith('event:')) {
          currentEventType = trimmed.slice(6).trim();
        } else if (trimmed.startsWith('data:')) {
          const raw = trimmed.slice(5).trim();
          if (!raw || raw === '[DONE]') continue;

          try {
            const data = JSON.parse(raw);

            if (currentEventType === 'feedback') {
              // { user_feedback: "https://api.smith.langchain.com/api/v1/feedback/tokens/..." }
              feedbackUrls = data;
              logger.debug('Received feedback URLs', { threadId, keys: Object.keys(data) });
            } else if (currentEventType === 'values') {
              // Full graph state — keep overwriting; last one is the final state
              finalState = data;
            }
          } catch {
            logger.warn('Failed to parse SSE data line', { line: raw.substring(0, 100) });
          }
        }
      }
    });

    response.data.on('end', () => {
      if (!finalState) {
        return reject(new APIError('LangGraph stream ended without a values event', 502));
      }
      logger.info('Stream completed', { threadId, hasFeedbackUrls: !!feedbackUrls });
      resolve({ state: finalState, feedbackUrls });
    });

    response.data.on('error', (err) => {
      logger.error('Stream error', { threadId, error: err.message });
      reject(new APIError(`Stream error: ${err.message}`, 500));
    });
  });
}

// ---------------------------------------------------------------------------
// DynamoDB thread persistence
// ---------------------------------------------------------------------------

async function getUserThread(userId) {
  if (!config.dynamodb.enabled) return null;
  try {
    validateUserId(userId);
    const response = await docClient.send(new QueryCommand({
      TableName: config.dynamodb.tableName,
      KeyConditionExpression: 'userId = :userId',
      ExpressionAttributeValues: { ':userId': userId },
      ScanIndexForward: false,
      Limit: 1
    }));
    const thread = response.Items?.[0] ?? null;
    if (thread) logger.info('Found existing thread', { userId, threadId: thread.threadId });
    return thread;
  } catch (error) {
    if (error.name === 'ResourceNotFoundException' || error.name === 'ValidationException') {
      logger.warn('DynamoDB issue, returning null', { error: error.message });
      return null;
    }
    logger.logError(error, { operation: 'getUserThread', userId });
    throw new DatabaseError('Failed to retrieve user thread', error);
  }
}

async function saveUserThread(userId, threadId, metadata = {}) {
  if (!config.dynamodb.enabled) return;
  try {
    validateUserId(userId);
    validateThreadId(threadId);

    const now = new Date();
    await docClient.send(new PutCommand({
      TableName: config.dynamodb.tableName,
      Item: {
        userId,
        threadId,
        created: now.toISOString(),
        updatedAt: now.toISOString(),
        ttl: Math.floor(now.getTime() / 1000) + 18 * 60 * 60,
        ...metadata
      }
    }));
    logger.info('Thread saved', { userId, threadId });
  } catch (error) {
    if (error.name === 'ResourceNotFoundException' || error.name === 'ValidationException') {
      logger.warn('DynamoDB issue, skipping persistence', { error: error.message });
      return;
    }
    logger.logError(error, { operation: 'saveUserThread', userId, threadId });
    throw new DatabaseError('Failed to save user thread', error);
  }
}

// ---------------------------------------------------------------------------
// Extract text from LangGraph state
// ---------------------------------------------------------------------------

function extractText(state) {
  try {
    const msgs = state?.messages;
    if (!Array.isArray(msgs) || msgs.length === 0) return null;
    const last = msgs[msgs.length - 1];

    if (Array.isArray(last.content)) {
      return last.content
        .filter(c => c.type === 'text' && c.text)
        .map(c => c.text)
        .join('') || null;
    }
    return typeof last.content === 'string' ? last.content : null;
  } catch {
    return null;
  }
}

// ---------------------------------------------------------------------------
// Primary public function
// ---------------------------------------------------------------------------

/**
 * Send a message to the LangGraph agent.
 *
 * Returns the assistant's reply and pre-signed LangSmith feedback URLs.
 * The frontend stores these URLs and POSTs to them when the user clicks 👍/👎.
 *
 * Flow:
 *   1. Resolve / create per-user thread (DynamoDB)
 *   2. POST /threads/{id}/runs/stream  with feedback_keys: ["user_feedback"]
 *   3. Parse SSE stream:
 *        event: feedback → capture pre-signed URLs
 *        event: values   → capture final graph state
 *   4. Return { threadId, message, feedbackUrls }
 *
 * @param {string}      userId
 * @param {string}      message
 * @param {string|null} organizationId
 * @returns {Promise<{
 *   threadId: string,
 *   message: string,
 *   feedbackUrls: { user_feedback: string } | null
 * }>}
 */
async function chat(userId, message, organizationId = null) {
  validateUserId(userId);
  validateUserMessage(message);

  // Resolve or create thread
  let threadId;
  const existing = await getUserThread(userId);

  if (existing?.threadId) {
    threadId = existing.threadId;
    logger.info('Using existing thread', { userId, threadId });
  } else {
    const t = await createThread();
    threadId = t.thread_id;
    logger.info('Created new thread', { userId, threadId });
    await saveUserThread(userId, threadId);
  }

  // Run and collect response + feedback URLs in a single request
  const { state, feedbackUrls } = await runWithFeedback(threadId, message, organizationId);

  const text = extractText(state);
  if (!text) {
    logger.warn('No text in final state', { threadId, preview: JSON.stringify(state).substring(0, 200) });
    throw new APIError('Agent returned an empty response', 502);
  }

  logger.info('Chat completed', {
    userId,
    threadId,
    responseLength: text.length,
    hasFeedbackUrls: !!feedbackUrls
  });

  return { threadId, message: text, feedbackUrls };
}

module.exports = {
  chat,
  // Lower-level exports (useful for testing / streaming extensions)
  createThread,
  runWithFeedback,
  getUserThread,
  saveUserThread,
  extractText
};
