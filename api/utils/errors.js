/**
 * Custom error classes for better error handling and debugging
 */

/**
 * Base application error class
 */
class ApplicationError extends Error {
  constructor(message, statusCode = 500, isOperational = true) {
    super(message);
    this.name = this.constructor.name;
    this.statusCode = statusCode;
    this.isOperational = isOperational;
    Error.captureStackTrace(this, this.constructor);
  }

  toJSON() {
    return {
      name: this.name,
      message: this.message,
      statusCode: this.statusCode,
      ...(process.env.NODE_ENV !== 'production' && { stack: this.stack })
    };
  }
}

/**
 * API request error (external service failures)
 */
class APIError extends ApplicationError {
  constructor(message, statusCode = 502, originalError = null) {
    super(message, statusCode, true);
    this.originalError = originalError;
  }
}

/**
 * Validation error (bad input)
 */
class ValidationError extends ApplicationError {
  constructor(message, fields = {}) {
    super(message, 400, true);
    this.fields = fields;
  }
}

/**
 * Database error (DynamoDB failures)
 */
class DatabaseError extends ApplicationError {
  constructor(message, originalError = null) {
    super(message, 500, true);
    this.originalError = originalError;
  }
}

/**
 * Bot framework error
 */
class BotError extends ApplicationError {
  constructor(message, originalError = null) {
    super(message, 500, true);
    this.originalError = originalError;
  }
}

/**
 * Timeout error
 */
class TimeoutError extends ApplicationError {
  constructor(message, operation) {
    super(message, 504, true);
    this.operation = operation;
  }
}

/**
 * Determines if an error is operational (expected) or programming error
 * @param {Error} error - The error to check
 * @returns {boolean} True if operational error
 */
function isOperationalError(error) {
  if (error instanceof ApplicationError) {
    return error.isOperational;
  }
  return false;
}

/**
 * Extracts useful error information for logging
 * @param {Error} error - The error object
 * @returns {Object} Sanitized error information
 */
function sanitizeError(error) {
  if (error instanceof ApplicationError) {
    return error.toJSON();
  }

  return {
    name: error.name || 'Error',
    message: error.message || 'Unknown error',
    statusCode: error.statusCode || 500,
    ...(process.env.NODE_ENV !== 'production' && { stack: error.stack })
  };
}

/**
 * Handles axios errors and converts them to APIError
 * @param {Error} error - Axios error
 * @returns {APIError} Converted error
 */
function handleAxiosError(error) {
  if (error.response) {
    // Server responded with error status
    return new APIError(
      `API request failed: ${error.response.status} ${error.response.statusText}`,
      error.response.status,
      error
    );
  } else if (error.request) {
    // Request made but no response
    return new APIError(
      'API request failed: No response received',
      503,
      error
    );
  } else {
    // Request setup error
    return new APIError(
      `API request failed: ${error.message}`,
      500,
      error
    );
  }
}

module.exports = {
  ApplicationError,
  APIError,
  ValidationError,
  DatabaseError,
  BotError,
  TimeoutError,
  isOperationalError,
  sanitizeError,
  handleAxiosError
};
