"""Add user-owned knowledge, immutable parsing, lexical index and RAG tasks."""

from alembic import op

revision = "m9h0i1j2k3l4"
down_revision = "l8g9h0i1j2k3"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        """
        CREATE TABLE knowledge_spaces (
            user_id UUID NOT NULL,
            name VARCHAR(120) NOT NULL,
            description TEXT NOT NULL,
            id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
        )
        """
    )
    op.execute("CREATE INDEX ix_knowledge_spaces_user_id ON knowledge_spaces (user_id)")
    op.execute(
        """
        CREATE TABLE knowledge_items (
            user_id UUID NOT NULL,
            title VARCHAR(240) NOT NULL,
            format VARCHAR(16) NOT NULL,
            tags JSONB NOT NULL,
            origin JSONB NOT NULL,
            latest_version_id UUID,
            published_version_id UUID,
            deleted_at TIMESTAMP WITH TIME ZONE,
            id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
        )
        """
    )
    op.execute("CREATE INDEX ix_knowledge_items_user_id ON knowledge_items (user_id)")
    op.execute(
        """
        CREATE TABLE knowledge_memberships (
            space_id UUID NOT NULL,
            item_id UUID NOT NULL,
            PRIMARY KEY (space_id, item_id),
            FOREIGN KEY(space_id) REFERENCES knowledge_spaces (id) ON DELETE CASCADE,
            FOREIGN KEY(item_id) REFERENCES knowledge_items (id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        """
        CREATE TABLE knowledge_item_versions (
            item_id UUID NOT NULL,
            version INTEGER NOT NULL,
            file_id UUID,
            content_hash VARCHAR(64) NOT NULL,
            source JSONB NOT NULL,
            published_parse_id UUID,
            id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            UNIQUE (item_id, version),
            FOREIGN KEY(item_id) REFERENCES knowledge_items (id) ON DELETE CASCADE,
            FOREIGN KEY(file_id) REFERENCES document_files (id) ON DELETE SET NULL
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_knowledge_item_versions_item_id ON knowledge_item_versions (item_id)"
    )
    op.execute(
        """
        CREATE TABLE knowledge_parse_runs (
            version_id UUID NOT NULL,
            parser_version VARCHAR(40) NOT NULL,
            status VARCHAR(20) NOT NULL,
            nodes JSONB NOT NULL,
            warnings JSONB NOT NULL,
            coverage JSONB NOT NULL,
            id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            FOREIGN KEY(version_id) REFERENCES knowledge_item_versions (id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_knowledge_parse_runs_version_id ON knowledge_parse_runs (version_id)"
    )
    op.execute(
        """
        CREATE TABLE knowledge_chunks (
            parse_id UUID NOT NULL,
            node_id VARCHAR(160) NOT NULL,
            position INTEGER NOT NULL,
            start INTEGER NOT NULL,
            "end" INTEGER NOT NULL,
            heading TEXT NOT NULL,
            locator VARCHAR(500) NOT NULL,
            text TEXT NOT NULL,
            terms TEXT[] NOT NULL,
            id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            UNIQUE (parse_id, position),
            FOREIGN KEY(parse_id) REFERENCES knowledge_parse_runs (id) ON DELETE CASCADE
        )
        """
    )
    op.execute("CREATE INDEX ix_knowledge_chunks_parse_id ON knowledge_chunks (parse_id)")
    op.execute(
        """
        CREATE TABLE knowledge_jobs (
            user_id UUID NOT NULL,
            request_key UUID NOT NULL,
            request_hash VARCHAR(64) NOT NULL,
            item_id UUID NOT NULL,
            version_id UUID NOT NULL,
            parse_id UUID,
            status VARCHAR(20) NOT NULL,
            attempts INTEGER NOT NULL,
            error TEXT NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            UNIQUE (user_id, request_key),
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
            FOREIGN KEY(item_id) REFERENCES knowledge_items (id) ON DELETE CASCADE,
            FOREIGN KEY(version_id) REFERENCES knowledge_item_versions (id) ON DELETE CASCADE
        )
        """
    )
    op.execute("CREATE INDEX ix_knowledge_jobs_status ON knowledge_jobs (status)")
    op.execute("CREATE INDEX ix_knowledge_jobs_user_id ON knowledge_jobs (user_id)")
    op.execute(
        """
        CREATE TABLE rag_runs (
            user_id UUID NOT NULL,
            request_key UUID NOT NULL,
            request_hash VARCHAR(64) NOT NULL,
            status VARCHAR(20) NOT NULL,
            request JSONB NOT NULL,
            evidence JSONB NOT NULL,
            result JSONB NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            UNIQUE (user_id, request_key),
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
        )
        """
    )
    op.execute("CREATE INDEX ix_rag_runs_user_id ON rag_runs (user_id)")
    op.execute("CREATE INDEX ix_rag_runs_status ON rag_runs (status)")
    op.execute("CREATE INDEX ix_knowledge_chunks_terms ON knowledge_chunks USING gin (terms)")


def downgrade():
    op.drop_table("rag_runs")
    op.drop_table("knowledge_jobs")
    op.drop_table("knowledge_chunks")
    op.drop_table("knowledge_parse_runs")
    op.drop_table("knowledge_item_versions")
    op.drop_table("knowledge_memberships")
    op.drop_table("knowledge_items")
    op.drop_table("knowledge_spaces")
