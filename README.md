# AlgoTrader

AlgoTrader is an experimental trading project for collecting market data,
visualizing live and historical charts with
[Lightweight Charts](https://tradingview.github.io/lightweight-charts/), and running
historical backtests with fixed or varying parameters.

To install a packaged version, follow the [installation guide](release/README.md).

## Run a development checkout

Install Docker with Compose v2 and BuildKit, GNU Make, and Python 3.12–3.15 with
venv support and PyYAML for configuration generation. From the repository root,
copy the example and fill in your broker credentials before starting the stack.

```sh
cp config/.env.secrets.example config/.env.secrets.local
```

**Broker account.** You can use your existing cTrader demo or live account.
If you need an account, IC Trading is one option. The AlgoTrader maintainer may
earn a commission if you sign up through this [IC Trading affiliate link](https://www.ictrading.com?camp=86158).

For cTrader application registration and the local callback, see
[broker authorization](broker-service/README.md#local-browser-authorization).

```sh
make up-build
```

Open [the frontend](http://localhost:5173). To stop the stack, run `make down`.
Compose targets generate the runtime environment from [shared settings](config/topology.yaml)
and local secrets. To override ports or resources on your machine, copy the
[override example](config/topology.local.example.yaml) to `config/topology.local.yaml`.
Recreate containers between backtests so active Runs can finish.

## Architecture

```mermaid
flowchart TB
    User([User]) --> UI[Frontend]
    UI <-->|WebSocket| Realtime[Realtime service]

    subgraph External[External market data]
        CTrader[cTrader Open API]
    end

    CTrader -->|Open API| Broker[Broker service]
    Realtime <-->|Stream reads and updates| Redis[(Redis Streams)]
    Broker -->|Ticks and candles| Redis

    subgraph Services[Processing services]
        Ingestion[Ingestion service]
        Indicators[Indicator API]
        Backtests[Backtester<br/>API + worker]
    end

    Redis -->|Closed candles| Ingestion
    Redis <-->|Candles / indicators| Indicators
    Redis <-->|Notifications / changes and health| Backtests

    UI -.->|HTTP: indicators| Indicators
    UI -.->|HTTP: backtests| Backtests
    UI -.->|HTTP: markets and candles| DB[Database accessor API]

    UI -.->|HTTP: history downloads| Ingestion
    Ingestion -->|Request history| Broker
    Ingestion -->|Store candles| DB
    Indicators <-->|Historical candles| DB
    Backtests <-->|Candles, runs and results| DB
    DB <--> Timescale[(TimescaleDB / PostgreSQL)]
```

Ingestion owns live M1 collection, requested historical downloads, and recovery
after an interruption. The chart can read stored history without starting a download.
The backtester API accepts work and a separate Linux worker executes it. Both use
the database accessor for durable state. With the default development ports,
explore requests and responses through the [accessor API](http://localhost:18000/docs)
and [backtester API](http://localhost:18002/docs).

## Develop and test locally

Run `make venvs` to install the Python services and shared libraries, or
`make venv SERVICE=backtester` for one service. Several services have a package
named `app`, so each gets its own environment. Set `PYTHON` to a supported
interpreter if the setup script’s default, `python3.15`, is unavailable. The [VS Code workspace](algotrader.code-workspace)
selects an interpreter per folder. For a direct host launch, load the shared
and service-specific environment files and use host-reachable dependency addresses.
Compose supplies both automatically. For the frontend, run `nvm use` at the root
and `npm ci --prefix frontend`.

```sh
make test backtester
make test frontend
make verify
```

The [Makefile](Makefile) lists the other targets. For a live storage check,
use the [integration test setup](docs/operations/integration-tests.md).

To extend the application, see [strategy authoring](backtester/STRATEGIES.md)
and [adding an indicator](libs/indicator_engine/README.md#adding-an-indicator).
For the behavior shared across services, see [market data](docs/contracts/market-data.md)
and [backtests](docs/contracts/backtests.md).

## Development Disclaimer

This project is in active development and may undergo significant changes. **Backward compatibility is not guaranteed**—things might break! Please use this repository **for reference only** and not as a stable library.

## Trading Risk Disclaimer

Trading in derivative instruments—including futures, options, CFDs, Forex, and
certificates—carries significant risk and may not be appropriate for all
investors. There is a possibility of losing the entire initial investment or even more. **Use this project at your own risk.**

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.

This project makes use of third-party software so please check the [ATTRIBUTIONS.md](ATTRIBUTIONS.md) file for more information.
