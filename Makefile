.PHONY: help \
    deploy-betwar-betting-server deploy-betwar-betting-merged deploy-betwar-scraper \
    deploy-paradise-betting-server \
    deploy-love23-betting-server deploy-love23-scraper deploy-love23-scraper-ps3838 \
    deploy-playersfantasy-betting-server deploy-playersfantasy-scraper deploy-amapola-betting-server \
    deploy-all-betting deploy-all-scrapers deploy-all

help:
	@echo "Usage: make <target>"
	@echo ""
	@echo "Betting servers:"
	@echo "  deploy-betwar-betting-server     Build, push, and deploy betwar betting"
	@echo "  deploy-betwar-betting-merged     Build, push, and deploy betwar betting merged"
	@echo "  deploy-paradise-betting-server   Build, push, and deploy paradise betting"
	@echo "  deploy-love23-betting-server     Build, push, and deploy love23 betting"
	@echo "  deploy-playersfantasy-betting-server  Build, push, and deploy playersfantasy betting"
	@echo "  deploy-amapola-betting-server    Build, push, and deploy amapola betting"
	@echo ""
	@echo "Scrapers:"
	@echo "  deploy-betwar-scraper            Build, push, and deploy betwar scraper"
	@echo "  deploy-love23-scraper              Build, push, and deploy love23 scraper"
	@echo "  deploy-love23-scraper-ps3838       Build, push, and deploy love23 ps3838 scraper (test001)"
	@echo "  deploy-playersfantasy-scraper      Build, push, and deploy playersfantasy scraper"
	@echo ""
	@echo "Groups:"
	@echo "  deploy-all-betting               Deploy all betting servers"
	@echo "  deploy-all-scrapers              Deploy all scrapers"
	@echo "  deploy-all                       Deploy everything"

deploy-betwar-betting-server:
	./betwar-betting/tools/manual-deployment/template.sh
	./betwar-betting/tools/manual-deployment/deploy.sh

deploy-betwar-betting-merged:
	./betwar-betting-merged/tools/manual-deployment/template.sh
	./betwar-betting-merged/tools/manual-deployment/deploy.sh

deploy-paradise-betting-server:
	./paradise-betting/tools/manual-deployment/template.sh
	./paradise-betting/tools/manual-deployment/deploy.sh

deploy-love23-betting-server:
	./love23-betting/tools/manual-deployment/template.sh
	./love23-betting/tools/manual-deployment/deploy.sh

deploy-playersfantasy-betting-server:
	./playersfantasy-betting/tools/manual-deployment/template.sh
	./playersfantasy-betting/tools/manual-deployment/deploy.sh

deploy-amapola-betting-server:
	./amapola-betting/tools/manual-deployment/template.sh
	./amapola-betting/tools/manual-deployment/deploy.sh

deploy-betwar-scraper:
	./betwar-scraper/tools/manual-deployment/template.sh
	./betwar-scraper/tools/manual-deployment/deploy.sh

deploy-love23-scraper:
	./love23-scraper/tools/manual-deployment/template.sh
	./love23-scraper/tools/manual-deployment/deploy.sh

deploy-love23-scraper-ps3838:
	./love23-scraper/tools/manual-deployment/template.sh
	./love23-scraper/tools/manual-deployment/deploy-ps3838.sh

deploy-playersfantasy-scraper:
	./playersfantasy-scraper/tools/manual-deployment/template.sh
	./playersfantasy-scraper/tools/manual-deployment/deploy.sh

deploy-all-betting: deploy-betwar-betting-server deploy-betwar-betting-merged deploy-paradise-betting-server deploy-love23-betting-server deploy-playersfantasy-betting-server deploy-amapola-betting-server

deploy-all-scrapers: deploy-betwar-scraper deploy-love23-scraper deploy-playersfantasy-scraper

deploy-all: deploy-all-betting deploy-all-scrapers