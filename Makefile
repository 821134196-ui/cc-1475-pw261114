.PHONY: test run replay clean

test:
	python3 -m unittest discover -s tests -v

run:
	python3 -m dns_lab run --seeds 16

replay:
	python3 -m dns_lab replay --strategy ttl_dual --seed 7

replay-full:
	python3 -m dns_lab replay --strategy ttl_dual --seed 7 --full --probes

clean:
	rm -rf results .preview __pycache__ dns_lab/__pycache__ tests/__pycache__
