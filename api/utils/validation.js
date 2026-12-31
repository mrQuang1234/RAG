/**
 * Input validation utilities
 */

const { ValidationError } = require('./errors');

function validateRequiredString(value, fieldName) {
  if (typeof value !== 'string' || value.trim().length === 0) {
    throw new ValidationError(`${fieldName} is required and must be a non-empty string`, {
      [fieldName]: 'Required non-empty string'
    });
  }
}

function validateObject(value, fieldName) {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw new ValidationError(`${fieldName} must be a valid object`, {
      [fieldName]: 'Required object'
    });
  }
}

function validateThreadOptions(options = {}) {
  if (options.thread_id !== undefined) {
    validateRequiredString(options.thread_id, 'thread_id');
  }
  if (options.metadata !== undefined) {
    validateObject(options.metadata, 'metadata');
  }
  if (options.if_exists !== undefined && !['raise', 'do_nothing'].includes(options.if_exists)) {
    throw new ValidationError('if_exists must be "raise" or "do_nothing"', {
      if_exists: 'Must be "raise" or "do_nothing"'
    });
  }
}

function validateUserMessage(message) {
  validateRequiredString(message, 'message');
  if (message.length > 10000) {
    throw new ValidationError('Message is too long (max 10 000 characters)', {
      message: 'Maximum 10 000 characters'
    });
  }
}

function validateThreadId(threadId) {
  validateRequiredString(threadId, 'threadId');
}

function validateUserId(userId) {
  validateRequiredString(userId, 'userId');
}

/**
 * Removes angle brackets and trims whitespace to prevent injection.
 * @param {string} input
 * @returns {string}
 */
function sanitizeInput(input) {
  if (typeof input !== 'string') return input;
  return input.replace(/[<>]/g, '').trim();
}

module.exports = {
  validateRequiredString,
  validateObject,
  validateThreadOptions,
  validateUserMessage,
  validateThreadId,
  validateUserId,
  sanitizeInput
};
