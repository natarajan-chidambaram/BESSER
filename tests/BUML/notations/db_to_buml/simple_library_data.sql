-- Sample rows for simple_library.sql (loaded into the Docker MySQL only; the importer reads the schema).
INSERT INTO author (name, email) VALUES
  ('Ada Lovelace', 'ada@example.org'),
  ('Alan Turing', 'alan@example.org'),
  ('Grace Hopper', 'grace@example.org');

INSERT INTO publisher (name, country) VALUES
  ('Orbit Press', 'UK'),
  ('Harbor Books', 'USA');

INSERT INTO book (title, pages, author_id, publisher_id) VALUES
  ('Notes on the Analytical Engine', 120, 1, 1),
  ('Computing Machinery and Intelligence', 30, 2, 1),
  ('On Computable Numbers', 36, 2, 2),
  ('The Education of a Computer', 85, 3, 2);
