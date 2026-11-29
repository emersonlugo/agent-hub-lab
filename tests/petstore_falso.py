"""Petstore falsa para testes offline (httpx.MockTransport)."""

from __future__ import annotations

import json

import httpx

USUARIOS = {
    "user2": {
        "id": 2,
        "username": "user2",
        "firstName": "Ana",
        "lastName": "Souza",
        "email": "ana@example.com",
        "password": "segredo123",
        "phone": "+55 11 99999-0000",
        "userStatus": 1,
    }
}
PETS = [
    {"id": 1, "name": "Rex", "category": {"id": 1, "name": "Cães"}, "photoUrls": [], "status": "available"},
    {"id": 2, "name": "Mimi", "category": {"id": 2, "name": "Gatos"}, "photoUrls": [], "status": "available"},
    {"id": 3, "name": "Bob", "category": {"id": 1, "name": "Cães"}, "photoUrls": [], "status": "sold"},
]


class PetstoreFalsa:
    def __init__(self) -> None:
        self.pedidos: list[dict] = []
        self.chamadas: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        caminho = request.url.path.removeprefix("/api/v3")
        self.chamadas.append(f"{request.method} {caminho}")
        if request.method == "GET" and caminho == "/store/inventory":
            return httpx.Response(200, json={"available": 2, "sold": 1})
        if request.method == "GET" and caminho == "/pet/findByStatus":
            status = request.url.params.get("status")
            return httpx.Response(200, json=[p for p in PETS if p["status"] == status])
        if request.method == "GET" and caminho.startswith("/pet/") and caminho.removeprefix("/pet/").isdigit():
            pet = next((p for p in PETS if p["id"] == int(caminho.removeprefix("/pet/"))), None)
            return httpx.Response(200, json=pet) if pet else httpx.Response(404, text="Pet not found")
        if request.method == "GET" and caminho.startswith("/user/"):
            usuario = USUARIOS.get(caminho.removeprefix("/user/"))
            return httpx.Response(200, json=usuario) if usuario else httpx.Response(404, text="User not found")
        if request.method == "POST" and caminho == "/store/order":
            pedido = json.loads(request.content)
            self.pedidos.append(pedido)
            return httpx.Response(200, json=pedido)
        return httpx.Response(404)

    def transporte(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)
