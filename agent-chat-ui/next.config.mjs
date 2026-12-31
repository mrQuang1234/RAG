/** @type {import('next').NextConfig} */
const nextConfig = {
  experimental: {
    serverActions: {
      bodySizeLimit: "10mb",
    },
  },
  output: "standalone", // For Docker deployment

  // Prevent "Failed to find Server Action" errors caused by browser caching
  // stale JS bundles after a new Docker image is deployed to ECS.
  // Next.js static chunks (_next/static) are content-hashed and can be cached
  // long-term, but HTML pages must never be served stale so the browser always
  // fetches the latest chunk manifests.
  async headers() {
    return [
      {
        // HTML pages: always revalidate so the browser picks up new chunk URLs
        source: "/((?!_next/static|_next/image|favicon.ico).*)",
        headers: [
          {
            key: "Cache-Control",
            value: "no-cache, no-store, must-revalidate",
          },
        ],
      },
      {
        // Static assets are content-hashed → safe to cache long-term
        source: "/_next/static/:path*",
        headers: [
          {
            key: "Cache-Control",
            value: "public, max-age=31536000, immutable",
          },
        ],
      },
    ];
  },
};

export default nextConfig;
