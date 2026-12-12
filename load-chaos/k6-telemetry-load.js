import http from 'k6/http';
import { check, sleep } from 'k6';

export const options = {
  insecureSkipTLSVerify: true,
  stages: [
    { duration: '20s', target: 15 },
    { duration: '40s', target: 30 },
    { duration: '20s', target: 0 },
  ],
  thresholds: {
    http_req_failed: ['rate<0.01'],
    http_req_duration: ['p(95)<300'],
  },
};

export default function () {
  const payload = JSON.stringify({
    device_id: `tracker-${__VU}`,
    event_type: 'gps_heartbeat',
    payload: 'lat=55.7558,lon=37.6173',
  });

  const params = {
    headers: { 'Content-Type': 'application/json' },
  };

  const res = http.post('https://api.lab.rm.se/api/v1/events', payload, params);
  check(res, {
    'status is 201': (r) => r.status === 201,
  });
  sleep(0.2);
}
