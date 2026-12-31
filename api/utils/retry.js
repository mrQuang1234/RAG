/**
 * Retry utility with exponential backoff
 */

const logger = require('./logger');
const { TimeoutError } = require('./errors');

/**
 * Sleeps for specified milliseconds
 * @param {number} ms - Milliseconds to sleep
 * @returns {Promise<void>}
 */
function sleep(ms) {
  return new Promise(resolve => setTimeout(resolve, ms));
}

/**
 * Calculates exponential backoff delay
 * @param {number} attempt - Current attempt number (0-indexed)
 * @param {number} baseDelay - Base delay in milliseconds
 * @param {number} maxDelay - Maximum delay in milliseconds
 * @returns {number} Delay in milliseconds
 */
function calculateBackoff(attempt, baseDelay = 1000, maxDelay = 30000) {
  const exponentialDelay = baseDelay * Math.pow(2, attempt);
  const jitter = Math.random() * 0.3 * exponentialDelay; // Add 0-30% jitter
  return Math.min(exponentialDelay + jitter, maxDelay);
}

/**
 * Determines if error is retryable
 * @param {Error} error - Error to check
 * @returns {boolean} True if error should be retried
 */
function isRetryableError(error) {
  // Retry on network errors
  if (error.code === 'ECONNRESET' || error.code === 'ETIMEDOUT' || error.code === 'ENOTFOUND') {
    return true;
  }

  // Retry on specific HTTP status codes
  if (error.response) {
    const status = error.response.status;
    return status === 408 || status === 429 || status >= 500;
  }

  // Retry on timeout errors
  if (error instanceof TimeoutError) {
    return true;
  }

  return false;
}

/**
 * Retries an async operation with exponential backoff
 * @param {Function} operation - Async function to retry
 * @param {Object} options - Retry options
 * @param {number} options.maxAttempts - Maximum retry attempts
 * @param {number} options.baseDelay - Base delay in milliseconds
 * @param {number} options.maxDelay - Maximum delay in milliseconds
 * @param {Function} options.shouldRetry - Custom retry condition
 * @param {string} options.operationName - Name for logging
 * @returns {Promise<any>} Result of the operation
 * @throws {Error} Last error if all retries fail
 */
async function retryWithBackoff(operation, options = {}) {
  const {
    maxAttempts = 3,
    baseDelay = 1000,
    maxDelay = 30000,
    shouldRetry = isRetryableError,
    operationName = 'Operation'
  } = options;

  let lastError;

  for (let attempt = 0; attempt < maxAttempts; attempt++) {
    try {
      const result = await operation();

      if (attempt > 0) {
        logger.info(`${operationName} succeeded after ${attempt + 1} attempts`);
      }

      return result;
    } catch (error) {
      lastError = error;

      const isLastAttempt = attempt === maxAttempts - 1;
      const shouldRetryError = shouldRetry(error);

      if (isLastAttempt || !shouldRetryError) {
        logger.error(`${operationName} failed after ${attempt + 1} attempts`, {
          error: error.message,
          attempts: attempt + 1,
          willRetry: false
        });
        throw error;
      }

      const delay = calculateBackoff(attempt, baseDelay, maxDelay);
      logger.warn(`${operationName} failed, retrying in ${Math.round(delay)}ms`, {
        error: error.message,
        attempt: attempt + 1,
        maxAttempts,
        delay
      });

      await sleep(delay);
    }
  }

  throw lastError;
}

/**
 * Wraps an async function with timeout
 * @param {Function} operation - Async function to execute
 * @param {number} timeoutMs - Timeout in milliseconds
 * @param {string} operationName - Name for error message
 * @returns {Promise<any>} Result of the operation
 * @throws {TimeoutError} If operation times out
 */
async function withTimeout(operation, timeoutMs, operationName = 'Operation') {
  return Promise.race([
    operation(),
    new Promise((_, reject) =>
      setTimeout(
        () => reject(new TimeoutError(`${operationName} timed out after ${timeoutMs}ms`, operationName)),
        timeoutMs
      )
    )
  ]);
}

module.exports = {
  retryWithBackoff,
  withTimeout,
  isRetryableError,
  calculateBackoff,
  sleep
};
