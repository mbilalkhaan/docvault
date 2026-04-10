# DocVault — Agentic Document Management
# Common commands via Make
# Usage: make <target>

COMPOSE_FILE ?= docker-compose.lite.yml

.PHONY: help setup up down restart logs status backup reset-password clean

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

setup: ## Run first-time setup wizard
	@chmod +x setup.sh && ./setup.sh

up: ## Start all services
	docker compose -f $(COMPOSE_FILE) up -d

down: ## Stop all services
	docker compose -f $(COMPOSE_FILE) down

restart: ## Restart all services (re-reads .env)
	docker compose -f $(COMPOSE_FILE) up -d --force-recreate

logs: ## Tail logs from all services
	docker compose -f $(COMPOSE_FILE) logs -f --tail=50

logs-agent: ## Tail agent-worker logs only
	docker compose -f $(COMPOSE_FILE) logs -f --tail=100 agent-worker

status: ## Show service status
	@docker compose -f $(COMPOSE_FILE) ps

backup: ## Backup PostgreSQL database
	@mkdir -p backups
	@docker compose -f $(COMPOSE_FILE) exec -T postgres pg_dump -U $${POSTGRES_USER:-docvault} $${POSTGRES_DB:-docvault} > backups/pg_$$(date +%Y%m%d_%H%M%S).sql
	@echo "✓ Backup saved to backups/"

reset-password: ## Reset Paperless admin password
	@read -rp "New password: " pw; \
	docker compose -f $(COMPOSE_FILE) exec paperless-ngx python3 -c \
	"import django; import os; os.environ['DJANGO_SETTINGS_MODULE']='paperless.settings'; django.setup(); \
	from django.contrib.auth.models import User; u=User.objects.get(username='admin'); u.set_password('$$pw'); u.save(); \
	print('✓ Password updated')"

rebuild: ## Rebuild agent-worker after code changes
	docker compose -f $(COMPOSE_FILE) up -d --build agent-worker

full: ## Start full deployment (8 services)
	$(MAKE) up COMPOSE_FILE=docker-compose.yml

lite: ## Start lite deployment (5 services)
	$(MAKE) up COMPOSE_FILE=docker-compose.lite.yml

clean: ## ⚠️  Remove ALL data (documents, database, everything)
	@echo "⚠️  This will DELETE all documents, database, and configuration!"
	@read -rp "Type 'yes' to confirm: " confirm; \
	if [ "$$confirm" = "yes" ]; then \
	  docker compose -f $(COMPOSE_FILE) down -v; \
	  rm -rf data/; \
	  echo "✓ All data removed"; \
	else \
	  echo "Cancelled."; \
	fi
