from alembic import op

revision = "0001"
down_revision = None


def upgrade():
    for sql in """
 create table sessions(hash text primary key, csrf text not null, expires real not null);
 create table config(kind text,id text,version integer,data text,primary key(kind,id,version));
 create table runs(id text primary key,parent text,status text,created_at text,finished_at text,snapshot text,retention text,summary text,idem text unique,digest text);
 create index status_created on runs(status,created_at,id);
 create index created on runs(created_at,id);
 create table events(run text references runs(id) on delete cascade,seq integer,kind text,data text,primary key(run,seq));
 create table assets(run text primary key references runs(id) on delete cascade,expires real,data text);
 create index expires on assets(expires);
 create table revisions(id text primary key,run text references runs(id) on delete cascade,created_at text,content text)
 """.split(";"):
        op.execute(sql)
