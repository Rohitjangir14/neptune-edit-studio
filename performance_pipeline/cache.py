"""Bounded content-addressed derived data; atomic SQLite publication, no pickle."""
import hashlib,json,sqlite3,threading,time
from pathlib import Path

def key(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

class Cache:
    def __init__(self,root,max_bytes=1024*1024*1024):
        self.root=Path(root);self.root.mkdir(parents=True,exist_ok=True)
        self.limit=max_bytes;self.lock=threading.RLock();self.hits={};self.misses={};self.pending_used={};self.last_flush=time.monotonic()
        self.db=sqlite3.connect(self.root/'cache.sqlite3',check_same_thread=False)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=NORMAL')
        self.db.execute('CREATE TABLE IF NOT EXISTS entries(k TEXT PRIMARY KEY,kind TEXT,sha TEXT,data BLOB,n INTEGER,used REAL)');self.db.commit()
        # Covering metadata indexes keep quota/LRU checks from walking image
        # BLOB pages for every frame (quadratic I/O on a growing cache).
        self.db.execute('CREATE INDEX IF NOT EXISTS entry_size ON entries(n)')
        self.db.execute('CREATE INDEX IF NOT EXISTS entry_lru ON entries(used,k,n)');self.db.commit()
    def get(self,k,kind):
        with self.lock:
            row=self.db.execute('SELECT sha,data FROM entries WHERE k=? AND kind=?',(k,kind)).fetchone()
            if row and hashlib.sha256(row[1]).hexdigest()==row[0]:
                self.hits[kind]=self.hits.get(kind,0)+1
                self.pending_used[k]=time.time()
                if time.monotonic()-self.last_flush>=1:self._flush_used()
                return row[1]
            if row:self.db.execute('DELETE FROM entries WHERE k=?',(k,));self.db.commit()
            self.misses[kind]=self.misses.get(kind,0)+1
            return None
    def put(self,k,kind,data):
        self.put_many([(k,kind,data)])
    def put_many(self,rows):
        rows=[row for row in rows if len(row[2])<=self.limit]
        if not rows:return
        with self.lock:
            self._flush_used()
            try:
                self.db.executemany('INSERT OR REPLACE INTO entries VALUES(?,?,?,?,?,?)',
                    ((k,kind,hashlib.sha256(data).hexdigest(),data,len(data),time.time()) for k,kind,data in rows))
                size=self.db.execute('SELECT coalesce(sum(n),0) FROM entries INDEXED BY entry_size').fetchone()[0]
                while size>self.limit:
                    old,n=self.db.execute('SELECT k,n FROM entries INDEXED BY entry_lru ORDER BY used LIMIT 1').fetchone()
                    self.db.execute('DELETE FROM entries WHERE k=?',(old,));size-=n
                self.db.commit()
            except BaseException:
                self.db.rollback();raise
    def _flush_used(self):
        if self.pending_used:
            self.db.executemany('UPDATE entries SET used=? WHERE k=?',((used,k) for k,used in self.pending_used.items()));self.db.commit();self.pending_used.clear()
        self.last_flush=time.monotonic()
    def put_file(self,k,kind,path):
        from pathlib import Path
        path=Path(path)
        if path.stat().st_size>self.limit:return False
        self.put(k,kind,path.read_bytes());return True
    def stats(self):
        with self.lock:return {'hits':dict(self.hits),'misses':dict(self.misses),'payload_bytes':self.db.execute('SELECT coalesce(sum(n),0) FROM entries INDEXED BY entry_size').fetchone()[0],'limit_bytes':self.limit}
    def discard(self,keys):
        with self.lock:
            self.db.executemany('DELETE FROM entries WHERE k=?',((k,) for k in keys));self.db.commit()
    def close(self):
        with self.lock:self._flush_used();self.db.close()
