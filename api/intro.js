export default async function handler(req, res) {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Methods', 'GET, HEAD, OPTIONS');
  res.setHeader('Access-Control-Allow-Headers', '*');

  if (req.method === 'OPTIONS') {
    return res.status(200).end();
  }

  const videoID = req.query.videoID;
  if (!videoID || typeof videoID !== 'string') {
    return res.status(400).json({ error: 'Missing videoID' });
  }

  try {
    const upstream = await fetch(
      `https://morphe-smart-intro-skip.onrender.com/api/v1/intro?videoID=${encodeURIComponent(videoID)}`
    );
    const body = await upstream.text();
    res.status(upstream.status).setHeader('Content-Type', 'application/json').send(body);
  } catch (err) {
    res.status(502).json({ error: 'Upstream unavailable' });
  }
}
