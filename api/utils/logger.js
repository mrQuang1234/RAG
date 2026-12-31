/**
 * Structured logging utility for better observability
 */

const { config } = require('./config');

// Log levels
const LOG_LEVELS = {
  error: 0,
  warn: 1,
  info: 2,
  debug: 3
};

const currentLogLevel = LOG_LEVELS[config.logging.level] || LOG_LEVELS.info;

/**
 * Truncates large objects for logging
 * @param {any} obj - Object to truncate
 * @param {number} maxSize - Maximum string length
 * @returns {string} Truncated string
 */
function truncate(obj, maxSize = config.logging.maxBodySize) {
  if (obj === null || obj === undefined) {
    return String(obj);
  }

  try {
    const str = typeof obj === 'string' ? obj : JSON.stringify(obj);
    if (str.length <= maxSize) {
      return str;
    }
    return str.substring(0, maxSize) + `... (truncated, ${str.length - maxSize} chars omitted)`;
  } catch (error) {
    // Fallback for circular references or other JSON.stringify errors
    return '[Complex Object - Unable to stringify]';
  }
}

/**
 * Sanitizes sensitive data from logs
 * @param {Object} data - Data to sanitize
 * @param {WeakSet} [seen] - Set of objects already processed (prevents circular references)
 * @returns {Object} Sanitized data
 */
function sanitizeData(data, seen = new WeakSet()) {
  try {
    // Handle primitives and null
    if (!data || typeof data !== 'object') {
      return data;
    }

    // Detect circular references
    if (seen.has(data)) {
      return '[Circular Reference]';
    }
    seen.add(data);

    const sensitiveKeys = ['password', 'token', 'secret', 'apikey', 'authorization', 'appPassword'];

    // Handle arrays
    if (Array.isArray(data)) {
      return data.map(item => {
        if (typeof item === 'object' && item !== null) {
          try {
            return sanitizeData(item, seen);
          } catch (e) {
            return '[Error sanitizing item]';
          }
        }
        return item;
      });
    }

    // Handle objects
    const sanitized = {};
    for (const key in data) {
      try {
        // Use Object.prototype.hasOwnProperty to handle objects without hasOwnProperty method
        if (Object.prototype.hasOwnProperty.call(data, key)) {
          if (sensitiveKeys.some(sk => key.toLowerCase().includes(sk))) {
            sanitized[key] = '***REDACTED***';
          } else if (typeof data[key] === 'object' && data[key] !== null) {
            sanitized[key] = sanitizeData(data[key], seen);
          } else {
            sanitized[key] = data[key];
          }
        }
      } catch (e) {
        // If there's an error processing this key, skip it
        sanitized[key] = '[Error sanitizing value]';
      }
    }

    return sanitized;
  } catch (error) {
    // Ultimate fallback - return a safe string
    return '[Unable to sanitize data]';
  }
}

/**
 * Formats log entry with timestamp and context
 * @param {string} level - Log level
 * @param {string} message - Log message
 * @param {Object} metadata - Additional metadata
 * @returns {Object} Formatted log entry
 */
function formatLog(level, message, metadata = {}) {
  return {
    timestamp: new Date().toISOString(),
    level,
    message,
    ...sanitizeData(metadata),
    ...(config.server.isLambda && {
      requestId: process.env.AWS_REQUEST_ID,
      functionName: process.env.AWS_LAMBDA_FUNCTION_NAME
    })
  };
}

/**
 * Logs a message if current log level allows
 * @param {string} level - Log level
 * @param {string} message - Log message
 * @param {Object} metadata - Additional metadata
 */
function log(level, message, metadata = {}) {
  if (LOG_LEVELS[level] <= currentLogLevel) {
    const logEntry = formatLog(level, message, metadata);

    // In Lambda/production, use JSON format; in dev, use pretty format
    if (config.server.isLambda || config.server.environment === 'production') {
      console.log(JSON.stringify(logEntry));
    } else {
      const levelColors = {
        error: '\x1b[31m',
        warn: '\x1b[33m',
        info: '\x1b[36m',
        debug: '\x1b[90m'
      };
      const reset = '\x1b[0m';
      const color = levelColors[level] || '';

      console.log(`${color}[${logEntry.timestamp}] ${level.toUpperCase()}:${reset} ${message}`);
      if (Object.keys(metadata).length > 0) {
        console.log(truncate(sanitizeData(metadata)));
      }
    }
  }
}

/**
 * Logger instance with convenience methods
 */
const logger = {
  error: (message, metadata) => log('error', message, metadata),
  warn: (message, metadata) => log('warn', message, metadata),
  info: (message, metadata) => log('info', message, metadata),
  debug: (message, metadata) => log('debug', message, metadata),

  /**
   * Logs API request
   */
  logRequest: (method, url, data = null) => {
    if (config.logging.enableRequestLogging) {
      logger.info(`API Request: ${method} ${url}`, {
        method,
        url,
        ...(data && { data: truncate(data, 500) })
      });
    }
  },

  /**
   * Logs API response
   */
  logResponse: (method, url, status, data = null, duration = null) => {
    if (config.logging.enableRequestLogging) {
      logger.info(`API Response: ${method} ${url} - ${status}`, {
        method,
        url,
        status,
        ...(duration && { duration: `${duration}ms` }),
        ...(data && { data: truncate(data, 500) })
      });
    }
  },

  /**
   * Logs error with full context
   */
  logError: (error, context = {}) => {
    logger.error(error.message || 'Unknown error', {
      error: {
        name: error.name,
        message: error.message,
        stack: error.stack,
        ...error
      },
      ...context
    });
  }
};

module.exports = logger;
