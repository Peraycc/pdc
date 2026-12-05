-- M6: шахматы на Lichess — кого она знает и что помнит о его игре
CREATE TABLE IF NOT EXISTS chess_players(
    lichess_id TEXT PRIMARY KEY,
    name TEXT,
    user_id INTEGER,          -- человек (users.id), если знает, кто это
    conv_id INTEGER,          -- куда писать про партии
    data TEXT                 -- JSON: оценка силы, счёт, портрет, дебюты, яркие моменты
);
CREATE INDEX IF NOT EXISTS chess_players_user ON chess_players(user_id);
