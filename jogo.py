# -*- coding: utf-8 -*-
"""
Motor completo de regras multiplayer do FDP (Foi De Propósito).
Suporta até 12 jogadores por sala, 8 modos de jogo, reconexão por token,
cartas coringa editáveis e controle de tempo automático.
"""

import random
import secrets
import time
import uuid
from cards_data import WHITE_DECKS, BLACK_DECKS, DECK_METADATA

WILDCARD_TOKEN = "__WILDCARD__"

GAME_MODES = {
    "classico": {
        "id": "classico",
        "name": "Clássico (Original)",
        "desc": "O Juiz (FDP da Rodada) rotaciona e escolhe a combinação mais absurda.",
        "icon": "👑",
    },
    "aposta": {
        "id": "aposta",
        "name": "Aposta Arriscada (Dobro ou Nada)",
        "desc": "Depois das jogadas principais, há 15 segundos para apostar 1 ponto e enviar uma 2ª resposta. O vencedor leva o pote!",
        "icon": "🎰",
    },
    "reinado": {
        "id": "reinado",
        "name": "Reinado do FDP",
        "desc": "Quem vencer a rodada assume o trono e se torna o próximo Juiz.",
        "icon": "⚔️",
    },
    "democracia": {
        "id": "democracia",
        "name": "Democracia Caótica",
        "desc": "Sem Juiz! Todos jogam e todos votam na melhor resposta (não vale votar na própria).",
        "icon": "🗳️",
    },
    "relampago": {
        "id": "relampago",
        "name": "Modo Relâmpago (Speed FDP)",
        "desc": "Cronômetro implacável de 25 segundos. Quem dormir no ponto joga carta aleatória!",
        "icon": "⚡",
    },
    "caos_total": {
        "id": "caos_total",
        "name": "Caos Supremo (+Coringas & Apostas)",
        "desc": "Ativa Apostas, Cartas Coringa em branco e Troca Tática ao mesmo tempo!",
        "icon": "☢️",
    },
    "haiku_boost": {
        "id": "haiku_boost",
        "name": "Sobrevivência & Combos",
        "desc": "Prioriza cartas de escolha dupla/tripla (Compre 2, Jogue 3) e troca tática liberada.",
        "icon": "🔥",
    },
}

AVATARS = ["💀", "😈", "🤡", "👽", "🦊", "🐙", "🤖", "🔥", "⚡", "👑", "🦄", "🐸", "🦇", "🐍", "💣", "🥃"]


def generate_room_code(existing_codes):
    chars = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    for _ in range(200):
        code = "".join(secrets.choice(chars) for _ in range(6))
        if code not in existing_codes:
            return code
    return "".join(secrets.choice(chars) for _ in range(7))


class Player:
    def __init__(self, name, sid, avatar=None, token=None):
        self.token = token or str(uuid.uuid4())
        # ID público: é o único identificador enviado aos outros jogadores.
        # O token (secreto) nunca sai do servidor, exceto para o próprio dono.
        self.pid = uuid.uuid4().hex[:10]
        self.sid = sid
        self.name = name.strip()[:18] or "Anônimo"
        self.avatar = avatar if avatar in AVATARS else random.choice(AVATARS)
        self.hand = []
        self.score = 0
        self.connected = True
        self.departed = False
        self.free_mulligan_used = False
        self.last_seen = time.time()

    def to_public_dict(self, is_host=False, is_judge=False, has_submitted=False, has_voted=False):
        return {
            "id": self.pid,
            "name": self.name,
            "avatar": self.avatar,
            "score": self.score,
            "connected": self.connected and not self.departed,
            "departed": self.departed,
            "is_host": is_host,
            "is_judge": is_judge,
            "has_submitted": has_submitted,
            "has_voted": has_voted,
            "free_mulligan_used": self.free_mulligan_used,
        }


class FDPRoom:
    MAX_PLAYERS = 12
    MIN_PLAYERS = 3
    HAND_SIZE = 10
    HOST_GRACE_SECONDS = 20
    AFK_GRACE_SECONDS = 20

    def __init__(self, code, host_player):
        self.code = code
        self.created_at = time.time()
        self.last_activity = time.time()
        self.players = {host_player.token: host_player}
        self.player_order = [host_player.token]
        self.host_token = host_player.token

        # Configurações da Sala
        self.config = {
            "mode": "classico",
            "max_score": 7,
            "decks": list(DECK_METADATA.keys()),
            "wildcards_enabled": True,
            "timer_seconds": 60,
            "allow_reboot": True,
            "max_players": 12,
        }

        # Estado da Partida
        self.phase = "lobby"  # lobby | playing | betting | judging | voting | round_result | game_over
        self.round_number = 0
        self.judge_index = 0
        self.judge_token = None

        self.white_deck = []
        self.white_discard = []
        self.black_deck = []
        self.black_discard = []

        self.current_black_card = None
        self.submissions = []
        self.bet_pot = 0
        self.player_bet_used = set()
        self.votes_cast = {}  # voter_token -> entry_id

        self.round_winner_info = None
        self.game_winner_info = None
        self.history = []

        # Cronômetro
        self.timer_remaining = 0
        self.timer_active = False

    def touch(self):
        self.last_activity = time.time()

    def token_from_pid(self, pid):
        for t, p in self.players.items():
            if p.pid == pid:
                return t
        return None

    def pid_of(self, token):
        p = self.players.get(token)
        return p.pid if p else None

    def human_tokens(self):
        return [
            t for t in self.player_order
            if t in self.players and not self.players[t].departed
        ]

    def active_human_tokens(self):
        return [t for t in self.human_tokens() if self.players[t].connected]

    def add_player(self, name, sid, avatar=None, token=None):
        self.touch()
        # Reconexão por token
        if token and token in self.players:
            p = self.players[token]
            if p.departed:
                return None, False, "Você saiu desta partida e não pode voltar enquanto ela estiver em andamento."
            p.sid = sid
            p.connected = True
            p.last_seen = time.time()
            if name and name.strip():
                p.name = name.strip()[:18]
            if avatar in AVATARS:
                p.avatar = avatar
            return p, True, None

        if self.phase != "lobby":
            return None, False, "A partida já começou. Novos jogadores só podem entrar no Lobby."

        if len(self.human_tokens()) >= self.config["max_players"]:
            return None, False, f"Sala cheia! Limite de {self.config['max_players']} jogadores atingido."

        # Evitar nomes duplicados
        base_name = (name.strip()[:18] or "Jogador")
        existing_names = {p.name.lower() for p in self.players.values()}
        final_name = base_name
        suffix = 2
        while final_name.lower() in existing_names:
            final_name = f"{base_name[:15]} {suffix}"
            suffix += 1

        # Um token que não pertence a esta sala nunca é reutilizado.
        new_player = Player(final_name, sid, avatar=avatar)
        self.players[new_player.token] = new_player
        self.player_order.append(new_player.token)

        return new_player, False, None

    def disconnect_player(self, sid):
        for token, p in self.players.items():
            if p.sid == sid:
                self.touch()
                p.connected = False
                p.sid = None
                p.last_seen = time.time()
                return token
        return None

    def remove_player(self, token):
        if token not in self.players or self.players[token].departed:
            return False
        self.touch()
        player = self.players[token]
        was_active_game = self.phase not in ("lobby", "game_over")

        self.white_discard.extend([c for c in player.hand if c != WILDCARD_TOKEN])
        player.hand = []
        player.connected = False
        player.sid = None
        player.last_seen = time.time()

        if was_active_game:
            # Keep the seat and any submitted answer for the current game's history.
            # Mark it departed so it no longer blocks this or future rounds.
            player.departed = True
            self.votes_cast.pop(token, None)
            for submission in self.submissions:
                submission["votes"] = [v for v in submission["votes"] if v != token]
        else:
            self.players.pop(token, None)
            if token in self.player_order:
                self.player_order.remove(token)

        humans = self.human_tokens()
        if self.host_token == token:
            self.host_token = next(
                (t for t in self.active_human_tokens() if t != token),
                next((t for t in humans if t != token), None),
            )

        if was_active_game and len(humans) < self.MIN_PLAYERS:
            self._abort_game_for_min_players()
            return True

        if was_active_game and self.judge_token == token:
            self._assign_replacement_judge()

        if self.phase == "playing":
            self._check_all_submitted()
        elif self.phase == "betting":
            self._check_all_bets_done()
        elif self.phase == "voting":
            self._check_all_voted()
        return True

    def _assign_replacement_judge(self):
        candidates = self.active_human_tokens()
        if self.phase == "playing":
            unsubmitted = [t for t in candidates if not self._has_player_submitted(t)]
            if unsubmitted:
                candidates = unsubmitted
        if not candidates:
            candidates = self.human_tokens()
        self.judge_token = candidates[0] if candidates else None
        if self.judge_token in self.human_tokens():
            self.judge_index = self.human_tokens().index(self.judge_token)

    def _abort_game_for_min_players(self):
        """Return to lobby only when a departure leaves fewer than three seats."""
        self.phase = "lobby"
        self.timer_active = False
        self.timer_remaining = 0
        self.current_black_card = None
        self.submissions = []
        self.bet_pot = 0
        self.player_bet_used = set()
        self.votes_cast = {}
        self.round_winner_info = None
        self.game_winner_info = None
        self.judge_token = None
        self.round_number = 0

        for token, player in list(self.players.items()):
            if player.departed:
                self.players.pop(token, None)
                if token in self.player_order:
                    self.player_order.remove(token)
            else:
                player.score = 0
                player.hand = []
                player.free_mulligan_used = False

        humans = self.human_tokens()
        if self.host_token not in humans:
            self.host_token = humans[0] if humans else None

    def update_config(self, requester_token, new_config):
        if requester_token != self.host_token or self.phase != "lobby":
            return False, "Apenas o anfitrião pode alterar configurações no Lobby."

        if not isinstance(new_config, dict):
            return False, "Configuração inválida."

        mode = new_config.get("mode", self.config["mode"])
        if not isinstance(mode, str) or mode not in GAME_MODES:
            return False, "Modo de jogo inválido."

        max_score = new_config.get("max_score", self.config["max_score"])
        timer_sec = new_config.get("timer_seconds", self.config["timer_seconds"])
        if type(max_score) is not int or not 3 <= max_score <= 20:
            return False, "A pontuação máxima precisa ser um número entre 3 e 20."
        if type(timer_sec) is not int or not 0 <= timer_sec <= 180:
            return False, "O tempo precisa ser um número entre 0 e 180 segundos."

        decks = new_config.get("decks", self.config["decks"])
        if (
            not isinstance(decks, list)
            or not decks
            or any(not isinstance(d, str) or d not in DECK_METADATA for d in decks)
        ):
            return False, "Selecione ao menos um baralho válido."

        wildcards_enabled = new_config.get("wildcards_enabled", self.config["wildcards_enabled"])
        allow_reboot = new_config.get("allow_reboot", self.config["allow_reboot"])
        if type(wildcards_enabled) is not bool or type(allow_reboot) is not bool:
            return False, "As opções de cartas precisam ser booleanas."

        self.config["mode"] = mode
        self.config["max_score"] = max_score
        self.config["timer_seconds"] = timer_sec
        self.config["decks"] = list(dict.fromkeys(decks))
        self.config["wildcards_enabled"] = wildcards_enabled
        self.config["allow_reboot"] = allow_reboot

        if self.config["mode"] == "relampago":
            self.config["timer_seconds"] = 25
        elif self.config["mode"] == "caos_total":
            self.config["wildcards_enabled"] = True
            self.config["allow_reboot"] = True

        self.touch()
        return True, None

    def _build_decks(self):
        self.white_deck = []
        self.white_discard = []
        self.black_deck = []
        self.black_discard = []

        for d in self.config["decks"]:
            self.white_deck.extend(WHITE_DECKS.get(d, []))
            self.black_deck.extend(BLACK_DECKS.get(d, []))

        self.white_deck = list(dict.fromkeys(self.white_deck))

        if self.config["wildcards_enabled"] or self.config["mode"] == "caos_total":
            self.white_deck.extend([WILDCARD_TOKEN] * 18)

        random.shuffle(self.white_deck)

        if self.config["mode"] == "haiku_boost":
            multi = [c for c in self.black_deck if c["pick"] >= 2]
            single = [c for c in self.black_deck if c["pick"] == 1]
            random.shuffle(multi)
            random.shuffle(single)
            self.black_deck = []
            while multi or single:
                if multi:
                    self.black_deck.append(multi.pop())
                if single:
                    self.black_deck.append(single.pop())
                if single:
                    self.black_deck.append(single.pop())
        else:
            random.shuffle(self.black_deck)

    def _draw_white(self):
        if not self.white_deck:
            if not self.white_discard:
                for d in self.config["decks"]:
                    self.white_deck.extend(WHITE_DECKS.get(d, []))
            else:
                self.white_deck = self.white_discard[:]
                self.white_discard = []
            random.shuffle(self.white_deck)
        return self.white_deck.pop()

    def _draw_black(self):
        if not self.black_deck:
            self.black_deck = self.black_discard[:]
            self.black_discard = []
            random.shuffle(self.black_deck)
        return self.black_deck.pop()

    def _refill_hand(self, player, target_size=None):
        size = target_size or self.HAND_SIZE
        while len(player.hand) < size:
            player.hand.append(self._draw_white())

    def _uses_gambling(self):
        return self.config["mode"] in ("aposta", "caos_total")

    def _is_democracy(self):
        return self.config["mode"] == "democracia"

    def start_game(self, requester_token):
        if requester_token != self.host_token:
            return False, "Apenas o anfitrião pode iniciar a partida."

        if self.phase not in ("lobby", "game_over"):
            return False, "A partida atual ainda está em andamento."

        for token, player in list(self.players.items()):
            if player.departed:
                self.players.pop(token, None)
                if token in self.player_order:
                    self.player_order.remove(token)

        humans = self.human_tokens()
        if len(humans) < self.MIN_PLAYERS:
            return False, f"É necessário pelo menos {self.MIN_PLAYERS} jogadores para iniciar."

        self._build_decks()
        self.round_number = 0
        self.judge_index = -1
        self.current_black_card = None
        self.round_winner_info = None
        self.submissions = []
        self.bet_pot = 0
        self.player_bet_used = set()
        self.votes_cast = {}
        self.history = []
        self.game_winner_info = None

        for t in humans:
            p = self.players[t]
            p.score = 0
            p.hand = []
            p.free_mulligan_used = False
            self._refill_hand(p)

        self.start_next_round(advance_judge=True)
        return True, None

    def start_next_round(self, advance_judge=True, forced_judge_token=None):
        self.touch()
        self.round_number += 1
        self.submissions = []
        self.bet_pot = 0
        self.player_bet_used = set()
        self.votes_cast = {}
        self.round_winner_info = None

        humans = self.human_tokens()
        judge_candidates = self.active_human_tokens() or humans
        if not humans:
            self.phase = "lobby"
            self.timer_active = False
            return

        if self._is_democracy():
            self.judge_token = None
        elif forced_judge_token and forced_judge_token in judge_candidates:
            self.judge_token = forced_judge_token
            self.judge_index = humans.index(forced_judge_token)
        else:
            previous_judge = self.judge_token
            previous_index = (
                humans.index(previous_judge)
                if previous_judge in humans
                else self.judge_index
            )
            if not advance_judge and previous_judge in judge_candidates:
                chosen_judge = previous_judge
            else:
                chosen_judge = judge_candidates[0]
                if advance_judge:
                    for offset in range(1, len(humans) + 1):
                        candidate = humans[(previous_index + offset) % len(humans)]
                        if candidate in judge_candidates:
                            chosen_judge = candidate
                            break
            self.judge_token = chosen_judge
            self.judge_index = humans.index(chosen_judge)

        if self.current_black_card:
            self.black_discard.append(self.current_black_card)
        self.current_black_card = self._draw_black()

        pick = self.current_black_card["pick"]
        extra_draw = 2 if pick >= 3 else (1 if pick == 2 else 0)
        for t in humans:
            p = self.players[t]
            self._refill_hand(p, self.HAND_SIZE + extra_draw)

        self.phase = "playing"
        self._start_timer(self.config["timer_seconds"])

    def _start_timer(self, seconds):
        if seconds and seconds > 0:
            self.timer_remaining = seconds
            self.timer_active = True
        else:
            self.timer_remaining = 0
            self.timer_active = False

    def _expected_submitters(self):
        return [
            t for t in self.active_human_tokens()
            if t != self.judge_token
        ]

    def _has_player_submitted(self, token):
        return any(s["player_token"] == token and not s["is_bet"] for s in self.submissions)

    def submit_cards(self, player_token, card_indices, custom_texts=None, is_bet=False):
        self.touch()
        if type(is_bet) is not bool:
            return False, "Tipo de jogada inválido."
        if is_bet and self.phase != "betting":
            return False, "A janela de apostas ainda não abriu."
        if not is_bet and self.phase != "playing":
            return False, "Não é hora de jogar cartas."
        if player_token not in self.players:
            return False, "Jogador não encontrado."
        if player_token == self.judge_token:
            return False, "O Juiz da rodada não joga cartas!"

        player = self.players[player_token]
        pick = self.current_black_card["pick"]
        if player.departed or not player.connected:
            return False, "Você não está conectado à partida."

        if is_bet:
            if not self._uses_gambling():
                return False, "Apostas não estão ativadas neste modo."
            if not self._has_player_submitted(player_token):
                return False, "Envie sua jogada principal antes de apostar."
            if player_token in self.player_bet_used:
                return False, "Você já apostou nesta rodada."
            if player.score < 1:
                return False, "Você precisa de pelo menos 1 ponto para apostar!"
        else:
            if self._has_player_submitted(player_token):
                return False, "Você já enviou sua jogada nesta rodada."

        if not isinstance(card_indices, list) or len(card_indices) != pick:
            return False, f"Selecione exatamente {pick} carta(s) na ordem correta."
        if any(type(idx) is not int for idx in card_indices):
            return False, "Índice de carta inválido."

        if len(set(card_indices)) != len(card_indices):
            return False, "Não é possível selecionar a mesma carta duas vezes."

        if custom_texts is None:
            custom_texts = {}
        if not isinstance(custom_texts, dict):
            return False, "Texto das cartas inválido."
        chosen_cards = []
        for idx in card_indices:
            if type(idx) is not int or idx < 0 or idx >= len(player.hand):
                return False, "Índice de carta inválido."
            raw_card = player.hand[idx]
            if raw_card == WILDCARD_TOKEN:
                txt = str(custom_texts.get(str(idx), "")).strip()[:120]
                if not txt:
                    return False, "Escreva o texto da sua Carta Coringa antes de enviar!"
                chosen_cards.append(f"✨ {txt}")
            else:
                chosen_cards.append(raw_card)

        for idx in sorted(card_indices, reverse=True):
            removed = player.hand.pop(idx)
            if removed != WILDCARD_TOKEN:
                self.white_discard.append(removed)

        if is_bet:
            player.score -= 1
            self.bet_pot += 1
            self.player_bet_used.add(player_token)

        self.submissions.append({
            "entry_id": str(uuid.uuid4())[:8],
            "player_token": player_token,
            "cards": chosen_cards,
            "revealed": False,
            "is_bet": is_bet,
            "votes": [],
        })

        if is_bet:
            self._check_all_bets_done()
        else:
            self._check_all_submitted()
        return True, None

    def _check_all_submitted(self):
        expected = self._expected_submitters()
        if not expected:
            return
        if all(self._has_player_submitted(t) for t in expected):
            self._move_to_judging_or_voting()

    def _move_to_judging_or_voting(self):
        if self._uses_gambling():
            eligible_bettors = [
                t for t in self._expected_submitters()
                if self._has_player_submitted(t)
                and self.players[t].score >= 1
                and t not in self.player_bet_used
            ]
            if eligible_bettors:
                self.phase = "betting"
                self._start_timer(15)
                return
        self._enter_judging_or_voting()

    def _check_all_bets_done(self):
        if self.phase != "betting":
            return
        eligible_bettors = [
            t for t in self._expected_submitters()
            if self._has_player_submitted(t)
            and self.players[t].score >= 1
            and t not in self.player_bet_used
        ]
        if not eligible_bettors:
            self.timer_active = False
            self._enter_judging_or_voting()

    def _enter_judging_or_voting(self):
        random.shuffle(self.submissions)
        if self._is_democracy():
            for s in self.submissions:
                s["revealed"] = True
            self.phase = "voting"
            self._start_timer(max(30, self.config["timer_seconds"]) if self.config["timer_seconds"] else 0)
        else:
            self.phase = "judging"
            self._start_timer(self.config["timer_seconds"] if self.config["mode"] == "relampago" else 0)

    def reveal_submission(self, requester_token, entry_id):
        if self.phase != "judging":
            return False, "Fase inválida."
        if requester_token != self.judge_token:
            return False, "Apenas o Juiz pode revelar as cartas."
        if not isinstance(entry_id, str) or len(entry_id) > 40:
            return False, "Jogada inválida."
        for s in self.submissions:
            if s["entry_id"] == entry_id:
                s["revealed"] = True
                return True, None
        return False, "Jogada não encontrada."

    def reveal_all_submissions(self, requester_token):
        if self.phase != "judging":
            return False, "Fase inválida."
        if requester_token != self.judge_token:
            return False, "Apenas o Juiz pode revelar todas as cartas."
        for s in self.submissions:
            s["revealed"] = True
        return True, None

    def judge_pick_winner(self, requester_token, entry_id):
        self.touch()
        if self.phase != "judging":
            return False, "Não estamos na fase de julgamento."
        if requester_token != self.judge_token:
            return False, "Apenas o Juiz da rodada pode escolher a vencedora!"
        if not isinstance(entry_id, str) or len(entry_id) > 40:
            return False, "Jogada inválida."

        winner_entry = next((s for s in self.submissions if s["entry_id"] == entry_id), None)
        if not winner_entry:
            return False, "Jogada não encontrada."
        if winner_entry["player_token"] == requester_token:
            return False, "O Juiz não pode escolher a própria jogada."

        for s in self.submissions:
            s["revealed"] = True

        self._finalize_round([winner_entry])
        return True, None

    def cast_vote(self, voter_token, entry_id):
        self.touch()
        if self.phase != "voting":
            return False, "Não estamos em votação."
        if voter_token not in self.players or self.players[voter_token].departed:
            return False, "Jogador inválido."
        if voter_token in self.votes_cast:
            return False, "Você já votou nesta rodada."

        if not isinstance(entry_id, str) or len(entry_id) > 40:
            return False, "Jogada inválida."
        entry = next((s for s in self.submissions if s["entry_id"] == entry_id), None)
        if not entry:
            return False, "Jogada não encontrada."
        if entry["player_token"] == voter_token:
            return False, "Sem narcisismo! Você não pode votar na sua própria carta."

        self.votes_cast[voter_token] = entry_id
        entry["votes"].append(voter_token)
        self._check_all_voted()
        return True, None

    def _check_all_voted(self):
        voters = self.active_human_tokens()
        if voters and all(t in self.votes_cast for t in voters):
            self._resolve_democracy_round()

    def _resolve_democracy_round(self):
        if not self.submissions:
            self.start_next_round()
            return
        max_votes = max(len(s["votes"]) for s in self.submissions)
        if max_votes == 0:
            winners = [random.choice(self.submissions)]
        else:
            winners = [s for s in self.submissions if len(s["votes"]) == max_votes]
        self._finalize_round(winners)

    def _finalize_round(self, winner_entries):
        self.timer_active = False
        points_awarded = 1 + self.bet_pot
        winners_payload = []

        for entry in winner_entries:
            w_token = entry["player_token"]
            w_player = self.players.get(w_token)
            if w_player:
                w_player.score += points_awarded
                winners_payload.append({
                    "player_id": w_player.pid,
                    "player_name": w_player.name,
                    "player_avatar": w_player.avatar,
                    "cards": entry["cards"],
                    "entry_id": entry["entry_id"],
                    "points_gained": points_awarded,
                    "votes_count": len(entry["votes"]),
                })

        self.round_winner_info = {
            "black_card": self.current_black_card,
            "winners": winners_payload,
            "pot_bonus": self.bet_pot,
            "round_number": self.round_number,
        }

        if winners_payload:
            self.history.insert(0, {
                "round": self.round_number,
                "black": self.current_black_card["text"],
                "cards": winners_payload[0]["cards"],
                "winner": winners_payload[0]["player_name"],
                "avatar": winners_payload[0]["player_avatar"],
            })
            self.history = self.history[:15]

        max_score = self.config["max_score"]
        champion = None
        for p in self.players.values():
            if p.departed:
                continue
            if p.score >= max_score:
                if not champion or p.score > champion.score:
                    champion = p

        if champion:
            self.phase = "game_over"
            ranking = sorted(self.players.values(), key=lambda x: x.score, reverse=True)
            self.game_winner_info = {
                "winner_name": champion.name,
                "winner_avatar": champion.avatar,
                "winner_score": champion.score,
                "ranking": [
                    {"name": p.name, "avatar": p.avatar, "score": p.score}
                    for p in ranking
                    if not p.departed
                ],
            }
        else:
            self.phase = "round_result"

    def reboot_hand(self, player_token, card_indices, use_free=False):
        """Regra oficial Rebooting the Universe: trocar cartas gastando 1 ponto (ou 1 troca grátis por jogo)."""
        if not self.config["allow_reboot"]:
            return False, "Troca Tática está desativada nesta sala."
        if self.phase != "playing":
            return False, "Você só pode trocar cartas durante a fase de escolha."
        player = self.players.get(player_token)
        if not player:
            return False, "Jogador não encontrado."
        if player.departed or player_token == self.judge_token:
            return False, "O Juiz e quem saiu da sala não podem trocar cartas nesta rodada."
        if not player.connected or self._has_player_submitted(player_token):
            return False, "Você já enviou sua jogada ou está desconectado."
        if type(use_free) is not bool:
            return False, "Opção de troca inválida."
        if not isinstance(card_indices, list) or not card_indices:
            return False, "Selecione ao menos uma carta para trocar."

        valid_idxs = sorted(
            {i for i in card_indices if type(i) is int and 0 <= i < len(player.hand)},
            reverse=True,
        )
        if not valid_idxs:
            return False, "Nenhuma carta válida selecionada para troca."
        if any(type(i) is not int for i in card_indices) or len(valid_idxs) != len(card_indices):
            return False, "Há índices de carta inválidos ou repetidos."
        if len(set(valid_idxs)) != len(valid_idxs):
            return False, "Há índices de carta inválidos ou repetidos."

        if use_free:
            if player.free_mulligan_used:
                return False, "Você já usou sua troca gratuita nesta partida!"
            player.free_mulligan_used = True
        else:
            if player.score < 1:
                return False, "Você precisa de 1 ponto para fazer Troca Tática."
            player.score -= 1

        for idx in valid_idxs:
            removed = player.hand.pop(idx)
            if removed != WILDCARD_TOKEN:
                self.white_discard.append(removed)
        self._refill_hand(player, len(player.hand) + len(valid_idxs))
        return True, None

    def next_round_trigger(self, requester_token):
        if self.phase != "round_result":
            return False, "A rodada ainda não terminou."
        if requester_token != self.host_token and requester_token != self.judge_token:
            return False, "Apenas o Anfitrião ou o Juiz podem avançar para a próxima rodada."

        forced_judge = None
        if self.config["mode"] == "reinado" and self.round_winner_info:
            winners = self.round_winner_info.get("winners", [])
            human_winners = winners
            if human_winners:
                forced_judge = self.token_from_pid(human_winners[0]["player_id"])

        self.start_next_round(advance_judge=(forced_judge is None), forced_judge_token=forced_judge)
        return True, None

    def force_advance(self, requester_token):
        """Permite ao Host destravar a rodada caso alguém fique AFK."""
        if requester_token != self.host_token:
            return False, "Apenas o anfitrião pode forçar o avanço."
        if self.phase == "playing":
            self._auto_submit_missing()
            return True, None
        elif self.phase == "betting":
            self.timer_active = False
            self._enter_judging_or_voting()
            return True, None
        elif self.phase == "judging":
            return False, "Apenas o Juiz pode revelar as jogadas e escolher a vencedora."
            return True, None
        elif self.phase == "voting":
            self._resolve_democracy_round()
            return True, None
        elif self.phase == "round_result":
            return self.next_round_trigger(requester_token)
        return False, "Nada para avançar."

    def _auto_submit_missing(self):
        pick = self.current_black_card["pick"]
        for t in self._expected_submitters():
            if not self._has_player_submitted(t):
                p = self.players[t]
                if not p.connected or p.departed:
                    continue
                if len(p.hand) < pick:
                    self._refill_hand(p, self.HAND_SIZE)
                idxs = list(range(min(pick, len(p.hand))))
                custom = {}
                for i in idxs:
                    if p.hand[i] == WILDCARD_TOKEN:
                        custom[str(i)] = "Dormiu no ponto e jogou no automático."
                self.submit_cards(t, idxs, custom_texts=custom)
        if self.phase == "playing":
            self._move_to_judging_or_voting()

    def tick_timer(self):
        """Chamado a cada 1 segundo pelo background task."""
        if not self.timer_active or self.timer_remaining <= 0:
            return False
        self.timer_remaining -= 1
        if self.timer_remaining <= 0:
            self.timer_active = False
            if self.phase == "playing":
                self._auto_submit_missing()
                return True
            elif self.phase == "judging":
                # O cronômetro termina, mas a decisão continua sendo exclusiva do Juiz.
                return True
            elif self.phase == "betting":
                self._enter_judging_or_voting()
                return True
            elif self.phase == "voting":
                self._resolve_democracy_round()
                return True
        return False

    def maintenance(self, now=None):
        """Chamado 1x/s. Passa o posto de anfitrião se ele ficar offline e
        destrava a rodada quando jogadores ficam desconectados por muito tempo.
        Retorna True se o estado mudou."""
        now = now or time.time()
        changed = False
        humans = [self.players[t] for t in self.human_tokens()]
        if not humans:
            return False

        expired_offline_tokens = [
            p.token for p in humans
            if not p.connected and now - p.last_seen > 7200
        ]
        for token in expired_offline_tokens:
            self.remove_player(token)
            changed = True
            if self.phase == "lobby":
                return True
        humans = [self.players[t] for t in self.human_tokens()]
        if not humans:
            return changed

        host = self.players.get(self.host_token)
        if host and not host.connected and now - host.last_seen > self.HOST_GRACE_SECONDS:
            new_host = next((p for p in humans if p.connected), None)
            if new_host:
                self.host_token = new_host.token
                changed = True

        judge = self.players.get(self.judge_token)
        if (
            self.phase in ("playing", "judging")
            and judge
            and (not judge.connected or judge.departed)
            and now - judge.last_seen > self.AFK_GRACE_SECONDS
        ):
            self._assign_replacement_judge()
            changed = True

        gone_long = any(
            (not p.connected) and now - p.last_seen > self.AFK_GRACE_SECONDS for p in humans
        )
        if gone_long:
            before = (self.phase, len(self.submissions), len(self.votes_cast), self.judge_token)
            if self.phase == "playing":
                self._check_all_submitted()
            elif self.phase == "voting":
                self._check_all_voted()
            after = (self.phase, len(self.submissions), len(self.votes_cast), self.judge_token)
            if before != after:
                changed = True
        return changed

    def reset_to_lobby(self, requester_token):
        if requester_token != self.host_token or self.phase != "game_over":
            return False, "Apenas o anfitrião pode voltar ao Lobby depois do fim da partida."
        for token, player in list(self.players.items()):
            if player.departed:
                self.players.pop(token, None)
                if token in self.player_order:
                    self.player_order.remove(token)
        self.phase = "lobby"
        self.timer_active = False
        self.timer_remaining = 0
        self.submissions = []
        self.votes_cast = {}
        self.current_black_card = None
        self.round_winner_info = None
        self.game_winner_info = None
        return True, None

    def get_state_for_player(self, viewer_token):
        viewer = self.players.get(viewer_token)
        players_list = []
        ordered_tokens = list(self.player_order)

        for t in ordered_tokens:
            if t not in self.players:
                continue
            p = self.players[t]
            players_list.append(
                p.to_public_dict(
                    is_host=(t == self.host_token),
                    is_judge=(t == self.judge_token),
                    has_submitted=self._has_player_submitted(t),
                    has_voted=(t in self.votes_cast),
                )
            )

        public_submissions = []
        show_authors = self.phase in ("round_result", "game_over")
        for s in self.submissions:
            author = self.players.get(s["player_token"])
            is_mine = (s["player_token"] == viewer_token)
            public_submissions.append({
                "entry_id": s["entry_id"],
                "cards": s["cards"] if (s["revealed"] or show_authors) else [],
                "revealed": s["revealed"] or show_authors,
                "is_bet": s["is_bet"],
                "is_mine": is_mine,
                "votes_count": len(s["votes"]) if show_authors else None,
                "author_name": author.name if (show_authors and author) else None,
                "author_avatar": author.avatar if (show_authors and author) else None,
            })

        judge_player = self.players.get(self.judge_token)

        return {
            "room_code": self.code,
            "phase": self.phase,
            "round_number": self.round_number,
            "config": self.config,
            "players": players_list,
            "host_id": self.pid_of(self.host_token),
            "judge_id": self.pid_of(self.judge_token),
            "judge_name": judge_player.name if judge_player else None,
            "judge_avatar": judge_player.avatar if judge_player else None,
            "current_black_card": self.current_black_card,
            "submissions": public_submissions,
            "submissions_count": sum(
                1 for s in self.submissions
                if not s["is_bet"]
                and s["player_token"] in self.players
                and not self.players[s["player_token"]].departed
            ),
            "expected_submissions": len(self._expected_submitters()),
            "bet_pot": self.bet_pot,
            "timer_remaining": self.timer_remaining,
            "timer_active": self.timer_active,
            "round_winner": self.round_winner_info,
            "game_winner": self.game_winner_info,
            "history": self.history,
            "me": {
                "id": viewer.pid if viewer else None,
                "name": viewer.name if viewer else None,
                "avatar": viewer.avatar if viewer else None,
                "score": viewer.score if viewer else 0,
                "hand": viewer.hand if viewer else [],
                "is_host": (viewer_token == self.host_token),
                "is_judge": (viewer_token == self.judge_token),
                "has_submitted": self._has_player_submitted(viewer_token),
                "can_bet": (
                    self._uses_gambling()
                    and self.phase == "betting"
                    and viewer_token != self.judge_token
                    and self._has_player_submitted(viewer_token)
                    and viewer_token not in self.player_bet_used
                    and viewer is not None
                    and viewer.score >= 1
                ),
                "has_voted": (viewer_token in self.votes_cast),
                "free_mulligan_used": viewer.free_mulligan_used if viewer else True,
            },
        }
