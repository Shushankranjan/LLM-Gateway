import http from 'k6/http';
import { check } from 'k6';
import { Rate, Counter } from 'k6/metrics';

const success = new Rate('chat_success');
const backup = new Counter('backup_responses');
export const options = {
  scenarios: {
    traffic: { executor: 'constant-arrival-rate', exec: 'traffic', rate: 50,
      timeUnit: '1s', duration: '5m', preAllocatedVUs: 100, maxVUs: 200 },
    failure: { executor: 'shared-iterations', exec: 'failPrimary', vus: 1,
      iterations: 1, startTime: '150s', maxDuration: '10s' },
  },
  thresholds: {
    chat_success: ['rate>=0.99'],
    dropped_iterations: ['count==0'],
    'iterations{scenario:traffic}': ['count>=15000'],
    backup_responses: ['count>=7400'],
    checks: ['rate==1'],
  },
};

export function traffic() {
  const response = http.post('http://gateway:8000/v1/chat/completions', JSON.stringify({
    messages: [{ role: 'user', content: 'Load test' }], max_tokens: 10,
  }), { headers: { Authorization: `Bearer ${__ENV.GATEWAY_KEY}`, 'Content-Type': 'application/json' },
    timeout: '27s' });
  success.add(response.status === 200);
  if (response.status === 200 && response.headers['X-Provider'] === 'backup') backup.add(1);
}

export function failPrimary() {
  const response = http.post('http://mock-primary:8000/_control',
    JSON.stringify({ mode: 'error500' }), { headers: { 'Content-Type': 'application/json' } });
  check(response, { 'primary failure injected halfway': r => r.status === 200 });
}

export function handleSummary(data) {
  return { '/results/k6-summary.json': JSON.stringify(data, null, 2) };
}
