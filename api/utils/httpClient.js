/**
 * HTTP client with connection pooling, retry logic, and proper error handling
 */

const axios = require('axios');
const http = require('http');
const https = require('https');
const { config } = require('./config');
const { retryWithBackoff, withTimeout } = require('./retry');
const { handleAxiosError } = require('./errors');
const logger = require('./logger');

/**
 * Creates axios instance with connection pooling
 */
function createHttpClient() {
  const httpAgent = new http.Agent({
    keepAlive: config.performance.keepAlive,
    maxSockets: config.performance.maxSockets,
    maxFreeSockets: 10,
    timeout: 60000,
    freeSocketTimeout: 30000
  });

  const httpsAgent = new https.Agent({
    keepAlive: config.performance.keepAlive,
    maxSockets: config.performance.maxSockets,
    maxFreeSockets: 10,
    timeout: 60000,
    freeSocketTimeout: 30000
  });

  const instance = axios.create({
    timeout: config.api.timeout,
    httpAgent: config.performance.enableConnectionPooling ? httpAgent : undefined,
    httpsAgent: config.performance.enableConnectionPooling ? httpsAgent : undefined,
    validateStatus: (status) => status < 500, // Don't throw on 4xx errors
    headers: {
      'User-Agent': 'Example-Bot/1.0',
      'Accept': 'application/json',
      'Content-Type': 'application/json'
    }
  });

  // Request interceptor for logging
  instance.interceptors.request.use(
    (config) => {
      config.metadata = { startTime: Date.now() };
      logger.logRequest(config.method?.toUpperCase(), config.url, config.data);
      return config;
    },
    (error) => {
      logger.error('Request setup error', { error: error.message });
      return Promise.reject(error);
    }
  );

  // Response interceptor for logging and error handling
  instance.interceptors.response.use(
    (response) => {
      const duration = Date.now() - (response.config.metadata?.startTime || 0);
      logger.logResponse(
        response.config.method?.toUpperCase(),
        response.config.url,
        response.status,
        response.data,
        duration
      );
      return response;
    },
    (error) => {
      if (error.config?.metadata?.startTime) {
        const duration = Date.now() - error.config.metadata.startTime;
        logger.error('Request failed', {
          method: error.config.method?.toUpperCase(),
          url: error.config.url,
          duration: `${duration}ms`,
          error: error.message
        });
      }
      return Promise.reject(error);
    }
  );

  return instance;
}

// Singleton HTTP client
let httpClient = null;

/**
 * Gets or creates the HTTP client instance
 * @returns {import('axios').AxiosInstance}
 */
function getHttpClient() {
  if (!httpClient) {
    httpClient = createHttpClient();
  }
  return httpClient;
}

/**
 * Makes an HTTP request with retry logic
 * @param {Object} requestConfig - Axios request configuration
 * @param {Object} retryOptions - Retry options
 * @returns {Promise<any>} Response data
 */
async function makeRequest(requestConfig, retryOptions = {}) {
  const client = getHttpClient();

  const operation = async () => {
    try {
      const response = await client.request(requestConfig);

      // Handle 4xx errors
      if (response.status >= 400 && response.status < 500) {
        throw handleAxiosError({
          response,
          message: `Request failed with status ${response.status}`
        });
      }

      return response.data;
    } catch (error) {
      throw handleAxiosError(error);
    }
  };

  const options = {
    maxAttempts: config.api.retryAttempts,
    baseDelay: config.api.retryDelay,
    operationName: `${requestConfig.method || 'GET'} ${requestConfig.url}`,
    ...retryOptions
  };

  return retryWithBackoff(operation, options);
}

/**
 * Makes a GET request
 * @param {string} url - Request URL
 * @param {Object} config - Additional axios config
 * @returns {Promise<any>} Response data
 */
async function get(url, config = {}) {
  return makeRequest({ method: 'GET', url, ...config });
}

/**
 * Makes a POST request
 * @param {string} url - Request URL
 * @param {any} data - Request body
 * @param {Object} config - Additional axios config
 * @returns {Promise<any>} Response data
 */
async function post(url, data, config = {}) {
  return makeRequest({ method: 'POST', url, data, ...config });
}

/**
 * Makes a PUT request
 * @param {string} url - Request URL
 * @param {any} data - Request body
 * @param {Object} config - Additional axios config
 * @returns {Promise<any>} Response data
 */
async function put(url, data, config = {}) {
  return makeRequest({ method: 'PUT', url, data, ...config });
}

/**
 * Makes a DELETE request
 * @param {string} url - Request URL
 * @param {Object} config - Additional axios config
 * @returns {Promise<any>} Response data
 */
async function deleteRequest(url, config = {}) {
  return makeRequest({ method: 'DELETE', url, ...config });
}

/**
 * Destroys the HTTP client and cleans up connections
 */
function destroyHttpClient() {
  if (httpClient) {
    // Axios doesn't have a built-in destroy method, but we can clear the instance
    httpClient = null;
  }
}

module.exports = {
  getHttpClient,
  makeRequest,
  get,
  post,
  put,
  delete: deleteRequest,
  destroyHttpClient
};
