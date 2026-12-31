/**
 * Configuration module — centralises all environment variable access
 * and validates required values at startup.
 */

class ConfigurationError extends Error {
  constructor(message) {
    super(message);
    this.name = 'ConfigurationError';
  }
}

function getRequiredEnv(name, defaultValue = undefined) {
  const value = process.env[name] || defaultValue;
  if (!value) {
    throw new ConfigurationError(`Missing required environment variable: ${name}`);
  }
  return value;
}

function getOptionalEnv(name, defaultValue) {
  return process.env[name] || defaultValue;
}

const config = {
  // Server
  server: {
    port: getOptionalEnv('PORT', getOptionalEnv('port', '3978')),
    environment: getOptionalEnv('NODE_ENV', 'production'),
    isLambda: !!process.env.LAMBDA_TASK_ROOT
  },

  // LangGraph API
  api: {
    baseUrl: getOptionalEnv('BASE_URL', 'https://api.example.com'),
    assistantId: getOptionalEnv('ASSISTANT_ID', 'example_chatbot'),
    timeout: parseInt(getOptionalEnv('API_TIMEOUT', '30000'), 10),
    retryAttempts: parseInt(getOptionalEnv('API_RETRY_ATTEMPTS', '3'), 10),
    retryDelay: parseInt(getOptionalEnv('API_RETRY_DELAY', '1000'), 10)
  },

  // AWS
  aws: {
    region: getOptionalEnv('AWS_REGION', getOptionalEnv('REGION', 'us-east-1'))
  },

  // DynamoDB (per-user thread persistence)
  dynamodb: {
    tableName: getOptionalEnv('DYNAMODB_TABLE_NAME', 'ChatThreads'),
    region: getOptionalEnv('AWS_REGION', getOptionalEnv('REGION', 'us-east-1')),
    enabled: getOptionalEnv('DYNAMODB_ENABLED', 'true') === 'true'
  },

  // Logging
  logging: {
    level: getOptionalEnv('LOG_LEVEL', 'info'),
    maxBodySize: parseInt(getOptionalEnv('LOG_MAX_BODY_SIZE', '1000'), 10),
    enableRequestLogging: getOptionalEnv('LOG_REQUESTS', 'true') === 'true'
  },

  // Performance
  performance: {
    enableConnectionPooling: getOptionalEnv('ENABLE_CONNECTION_POOLING', 'true') === 'true',
    maxSockets: parseInt(getOptionalEnv('MAX_SOCKETS', '50'), 10),
    keepAlive: getOptionalEnv('KEEP_ALIVE', 'true') === 'true'
  },

  // LangSmith (user-feedback submission)
  langsmith: {
    apiKey: getOptionalEnv('LANGSMITH_API_KEY', ''),
    baseUrl: getOptionalEnv('LANGSMITH_BASE_URL', 'https://api.smith.langchain.com')
  }
};

function validateConfig() {
  const errors = [];

  if (isNaN(config.server.port) || config.server.port < 1 || config.server.port > 65535) {
    errors.push('Invalid port number');
  }

  if (config.api.timeout < 1000 || config.api.timeout > 300000) {
    errors.push('API timeout must be between 1000ms and 300000ms');
  }

  if (config.api.retryAttempts < 0 || config.api.retryAttempts > 10) {
    errors.push('API retry attempts must be between 0 and 10');
  }

  try {
    new URL(config.api.baseUrl);
  } catch {
    errors.push(`Invalid BASE_URL: ${config.api.baseUrl}`);
  }

  if (errors.length > 0) {
    throw new ConfigurationError(`Configuration validation failed:\n${errors.join('\n')}`);
  }
}

try {
  validateConfig();
} catch (error) {
  console.error('Configuration validation failed:', error.message);
  if (config.server.environment === 'production') {
    throw error;
  }
}

module.exports = {
  config,
  ConfigurationError,
  getRequiredEnv,
  getOptionalEnv,
  validateConfig
};
