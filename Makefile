.PHONY: build install check clean

build:
	rm -rf .build
	sh scripts/copy-application.sh .build

install: build
	sh scripts/install.sh

check: build
	PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests --buffer
	for file in runtime/*.mjs runtime/tools/*.mjs tests/*.mjs; do node --check "$$file" || exit; done
	AGENTBOX_HOST_TOOLS=0 node --test --test-reporter=spec tests/*.test.mjs
	sh -n scripts/install.sh
	sh -n scripts/copy-application.sh

clean:
	rm -rf .build
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	find . -type f \( -name '*.pyc' -o -name '*.pyo' \) -delete
