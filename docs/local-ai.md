# Local AI: a model on your own computer

Glance can use a language model that runs on your computer, through
[Ollama](https://ollama.com) or any local server that speaks the OpenAI API (LM Studio,
llama.cpp's `llama-server`). It needs no account and no API key. It runs on this computer, so
your text never leaves it.

## Set it up with Ollama

1. Install Ollama. On Linux:

   ```sh
   curl -fsSL https://ollama.com/install.sh | sh
   ```

   On macOS, download the app from <https://ollama.com/download> or run
   `brew install ollama`. The installer starts the server. If it is not running, start it
   with `ollama serve`.

2. Download a model. `llama3.2` (3B, about 2 GB) is small and quick:

   ```sh
   ollama pull llama3.2
   ```

3. Tell Glance to use it:

   ```sh
   glance backend use local      # `glance backend use ollama` does the same
   ```

`glance backend list` shows the **local** row as *ready*, *not running* (no server answers)
or *no models* (the server has no model yet). It also shows which server and model Glance
found. `glance doctor` checks the same things while local is the AI in use.

## Choose the model

When you have not picked a model, Glance chooses one of the models you have installed. It
looks for `llama3.2`, `llama3.1`, `gemma3`, `qwen2.5`, `mistral`, `phi4` and `phi3`, in that
order, and otherwise takes the first one listed. To choose a model yourself:

```sh
glance backend model local qwen2.5:7b
glance backend model local --default   # go back to picking one automatically
```

A bigger model gives better suggestions but answers more slowly. Models whose names contain
`embed` cannot write text, so Glance never picks them.

## LM Studio, llama.cpp and other servers

If Ollama is not running, Glance tries LM Studio's server at `http://localhost:1234/v1`.
Start the server in LM Studio's Developer tab and load a model. For a server on another
port, such as `llama-server` on port 8080, set its address in
`~/.config/glance/config.toml`:

```toml
[backend]
local_url = "http://localhost:8080/v1"
```

The address must be on this computer (`localhost`, `127.0.0.1` or `::1`). The local
backend refuses any other host, so its promise that your text stays on this computer always
holds.

The **api** backend can also use a local server without a key. Set `backend.api_provider` to
`openai` and give a localhost `backend.api_base_url`, and no key is asked for. A key is still
needed for any address that is not on this computer.

## Glance Shot images

Explain and Ask send the screenshot to the model only if the model can read images, for
example `llava`, `llama3.2-vision`, `gemma3` or `qwen2.5vl`. Glance asks Ollama's
`/api/show` or LM Studio's model list. With a text-only model, those two actions say that
they need a vision-capable AI. Extracting the text still works, on this computer.

## Speed

The first request after the model has been idle has to load it into memory, which can take
tens of seconds. Glance gives that request up to two minutes, and later requests at least
30 seconds. When you click into a text field, Glance asks Ollama to load the model in the
background, so it is usually ready before you need it. That request carries only the model's
name, never your text.
