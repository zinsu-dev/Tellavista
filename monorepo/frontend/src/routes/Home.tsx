import { useEffect, useState } from 'react';
import { api } from '../lib/api';

type Item = { id: number; name: string; description: string };

export default function Home() {
  const [health, setHealth] = useState('…');
  const [items, setItems] = useState<Item[]>([]);
  const [name, setName] = useState('');
  const [error, setError] = useState<string | null>(null);

  async function load() {
    try {
      setError(null);
      const [h, list] = await Promise.all([api.health(), api.items()]);
      setHealth(`${h.status} · ${h.app_env} · ${h.api_version}`);
      setItems(list);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to reach API. Is :8000 running?');
    }
  }

  useEffect(() => {
    void load();
  }, []);

  async function onCreate(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim()) return;
    try {
      await api.createItem(name.trim());
      setName('');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Create failed');
    }
  }

  return (
    <main style={{ maxWidth: 640, margin: '2rem auto', padding: '0 1rem', fontFamily: 'system-ui' }}>
      <h1>monorepo — React + FastAPI</h1>
      <p>
        API health: <code>{health}</code>{' '}
        <button onClick={() => void load()} style={{ marginLeft: 8 }}>
          Retry
        </button>
      </p>
      {error && <p style={{ color: 'crimson' }}>{error}</p>}
      <h2>Items (GET + POST /v1/items)</h2>
      <ul>
        {items.map((i) => (
          <li key={i.id}>
            <strong>{i.name}</strong> <span style={{ opacity: 0.7 }}>{i.description}</span>
          </li>
        ))}
      </ul>
      <form onSubmit={onCreate} style={{ display: 'flex', gap: 8, marginTop: 12 }}>
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="New item name"
          style={{ flex: 1, padding: 8 }}
        />
        <button type="submit" style={{ padding: '8px 16px' }}>
          Add
        </button>
      </form>
    </main>
  );
}
