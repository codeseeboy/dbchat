-- The database of the second demo project. customer_id is the customer number in the shop.
CREATE DATABASE helpdesk;
\connect helpdesk
CREATE TABLE agents (id int PRIMARY KEY, name text NOT NULL, team text NOT NULL);
CREATE TABLE tickets (
    id int PRIMARY KEY,
    customer_id int NOT NULL,
    subject text NOT NULL,
    priority text NOT NULL,
    status text NOT NULL,
    agent_id int NOT NULL REFERENCES agents(id),
    opened_at timestamp NOT NULL,
    internal_note text NOT NULL
);
COMMENT ON TABLE agents IS 'Helpdesk staff who answer tickets';
COMMENT ON TABLE tickets IS 'Problems reported by customers of the shop';
COMMENT ON COLUMN tickets.customer_id IS 'The id of the customer in the shop database';
COMMENT ON COLUMN tickets.priority IS 'low, normal or high';
COMMENT ON COLUMN tickets.status IS 'open, waiting or closed';

INSERT INTO agents SELECT i, 'Agent ' || i, (ARRAY['Billing','Delivery'])[1 + i % 2]
FROM generate_series(1, 4) i;
INSERT INTO tickets
SELECT i, 1 + (i * i) % 45,
       (ARRAY['Late delivery','Wrong invoice','Broken item','Return'])[1 + i % 4],
       (ARRAY['normal','high','low'])[1 + i % 3], (ARRAY['open','closed','waiting','closed','closed'])[1 + i % 5],
       1 + i % 4, timestamp '2025-02-01 08:00' + (i * interval '50 hours'), 'secret note ' || i
FROM generate_series(1, 120) i;

GRANT USAGE ON SCHEMA public TO chatbot_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO chatbot_reader;
