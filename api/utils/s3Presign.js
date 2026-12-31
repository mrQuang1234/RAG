/**
 * S3 Presigned URL utility module
 * Handles generation of presigned URLs for S3 objects
 */

const { S3Client, GetObjectCommand } = require('@aws-sdk/client-s3');
const { getSignedUrl } = require('@aws-sdk/s3-request-presigner');
const logger = require('./logger');
const { config } = require('./config');

// Initialize S3 client
const s3Client = new S3Client({
  region: config.aws?.region || process.env.AWS_REGION || 'us-east-1'
});

/**
 * Parse S3 URI to extract bucket and key
 * @param {string} s3Uri - S3 URI in format s3://bucket-name/path/to/object
 * @returns {Object|null} Object with bucket and key, or null if invalid
 */
function parseS3Uri(s3Uri) {
  try {
    if (!s3Uri || typeof s3Uri !== 'string') {
      return null;
    }

    // Match s3://bucket/key pattern
    const match = s3Uri.match(/^s3:\/\/([^/]+)\/(.+)$/);
    if (!match) {
      return null;
    }

    const result = {
      bucket: match[1],
      key: match[2]
    };

    // Log for debugging
    logger.info('parseS3Uri - Input/Output', {
      input: {
        s3Uri: s3Uri,
        s3UriLength: s3Uri.length
      },
      output: {
        bucket: result.bucket,
        key: result.key,
        keyLength: result.key.length,
        keyBytes: Buffer.from(result.key).toString('hex')
      }
    });

    return result;
  } catch (error) {
    logger.error('Error parsing S3 URI', { s3Uri, error: error.message });
    return null;
  }
}

/**
 * Generate presigned URL for S3 object
 * @param {string} bucket - S3 bucket name
 * @param {string} key - S3 object key
 * @param {number} expiresIn - Expiration time in seconds (default: 3600 = 1 hour)
 * @returns {Promise<string>} Presigned URL
 */
async function generatePresignedUrl(bucket, key, expiresIn = 3600) {
  try {
    // Log input
    logger.info('generatePresignedUrl - Input', {
      bucket: bucket,
      key: key,
      keyLength: key.length,
      keyBytes: Buffer.from(key).toString('hex'),
      expiresIn: expiresIn
    });

    const command = new GetObjectCommand({
      Bucket: bucket,
      Key: key
    });

    const url = await getSignedUrl(s3Client, command, { expiresIn });

    // Extract path from URL for comparison
    const urlPath = url.split('?')[0].split('.com/')[1];

    // Log output
    logger.info('generatePresignedUrl - Output', {
      bucket: bucket,
      originalKey: key,
      presignedUrl: url,
      urlPath: urlPath,
      urlPathDecoded: decodeURIComponent(urlPath)
    });

    return url;
  } catch (error) {
    logger.error('Error generating presigned URL', {
      bucket,
      key,
      error: error.message
    });
    throw error;
  }
}

/**
 * Convert S3 URI to presigned URL
 * @param {string} s3Uri - S3 URI in format s3://bucket-name/path/to/object
 * @param {number} expiresIn - Expiration time in seconds (default: 3600 = 1 hour)
 * @returns {Promise<string>} Presigned URL or original URI if parsing fails
 */
async function convertS3UriToPresignedUrl(s3Uri, expiresIn = 3600) {
  try {
    const parsed = parseS3Uri(s3Uri);
    if (!parsed) {
      logger.warn('Invalid S3 URI, returning original', { s3Uri });
      return s3Uri;
    }

    const presignedUrl = await generatePresignedUrl(parsed.bucket, parsed.key, expiresIn);
    return presignedUrl;
  } catch (error) {
    logger.error('Error converting S3 URI to presigned URL', {
      s3Uri,
      error: error.message
    });
    // Return original URI on error
    return s3Uri;
  }
}

/**
 * Extract page number from link text
 * @param {string} linkText - Text like "filename.pdf - Page 3"
 * @returns {number|null} Page number or null if not found
 */
function extractPageNumber(linkText) {
  const match = linkText.match(/Page\s+(\d+)/i);
  return match ? parseInt(match[1], 10) : null;
}

/**
 * Extract document name from link text
 * @param {string} linkText - Text like "filename.pdf - Page 3"
 * @returns {string} Document name without page info
 */
function extractDocumentName(linkText) {
  return linkText.replace(/\s*-?\s*Page\s+\d+/i, '').trim();
}

/**
 * Format page numbers: consecutive pages as range (1-3), non-consecutive as list (1, 3, 5)
 * @param {number[]} pages - Sorted array of page numbers
 * @returns {string} Formatted page string
 */
function formatPageNumbers(pages) {
  if (pages.length === 0) return '';
  if (pages.length === 1) return `Page ${pages[0]}`;

  // Check if pages are consecutive
  let isConsecutive = true;
  for (let i = 1; i < pages.length; i++) {
    if (pages[i] !== pages[i - 1] + 1) {
      isConsecutive = false;
      break;
    }
  }

  if (isConsecutive) {
    return `Page ${pages[0]}-${pages[pages.length - 1]}`;
  } else {
    return `Page ${pages.join(', ')}`;
  }
}

/**
 * Process markdown text and replace S3 URIs with presigned URLs
 * Each page reference gets its own link with #page={page} parameter
 * Only processes S3 URIs, leaves HTTP/HTTPS links unchanged
 * @param {string} text - Text containing markdown links with S3 URIs
 * @param {number} expiresIn - Expiration time in seconds (default: 3600 = 1 hour)
 * @returns {Promise<string>} Text with S3 URIs replaced by presigned URLs with page anchors
 */
async function replaceS3UrisInMarkdown(text, expiresIn = 3600) {
  try {
    if (!text || typeof text !== 'string') {
      return text;
    }

    // Find all markdown links with S3 URIs ONLY: [text](s3://bucket/key)
    // This pattern specifically matches s3:// and will not match http:// or https://
    // Pattern handles S3 keys with spaces and parentheses like "file (Jan18).pdf" or "file (a(b)).pdf"
    // (?:[^)]|\)[^\s\[])* matches:
    //   - Any char except )
    //   - OR ) followed by a char that's not whitespace or [ (i.e., ) inside the filename)
    // This allows ) inside filenames but stops at the final ) of markdown link
    // const s3LinkPattern = /\[([^\]]+)\]\((s3:\/\/(?:[^)]|\)[^\s\[])*)\)/g;
    // const s3LinkPattern = /\[([^\]]+)\]\((s3:\/\/[^()\s]+(?:\([^()]*\)[^()\s]*)*)\)/g;
    const s3LinkPattern = /\[([^\]]+)\]\(\s*(s3:\/\/(?:[^()\[\]]+|\([^()]*\)|\[[^\]]*\])*)\s*\)/g;
    const matches = [...text.matchAll(s3LinkPattern)];

    if (matches.length === 0) {
      logger.debug('No S3 URIs found in text');
      return text;
    }

    logger.info('Found S3 URIs in markdown', { count: matches.length });

    // Build replacement map - process each link individually
    const replacements = new Map();

    for (const match of matches) {
      const fullMatch = match[0]; // [text](s3://...)
      const linkText = match[1]; // text
      const s3Uri = match[2]; // s3://...

      try {
        // Generate presigned URL for this S3 URI
        const presignedUrl = await convertS3UriToPresignedUrl(s3Uri, expiresIn);

        // Extract page number from link text
        const pageNum = extractPageNumber(linkText);

        // Add #page={page} to presigned URL if page number exists
        const urlWithPage = pageNum
          ? `${presignedUrl}#page=${pageNum}`
          : presignedUrl;

        // Create new link with original text and presigned URL with page anchor
        // Add line break after each link for better readability
        const newLink = `[${linkText}](${urlWithPage})  \n`;

        logger.debug('Processed link', {
          linkText,
          pageNum,
          hasPageAnchor: pageNum !== null
        });

        // Map original to new link
        replacements.set(fullMatch, newLink);

      } catch (error) {
        logger.error('Error processing link', {
          s3Uri,
          linkText,
          error: error.message
        });
        // Keep original link on error
        replacements.set(fullMatch, fullMatch);
      }
    }

    // Apply all replacements
    let processedText = text;
    for (const [original, replacement] of replacements.entries()) {
      processedText = processedText.replace(original, replacement);
    }

    return processedText;
  } catch (error) {
    logger.error('Error replacing S3 URIs in markdown', { error: error.message });
    // Return original text on error
    return text;
  }
}

module.exports = {
  parseS3Uri,
  generatePresignedUrl,
  convertS3UriToPresignedUrl,
  replaceS3UrisInMarkdown
};
