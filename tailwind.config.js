module.exports = {
  content: ['./app/templates/**/*.html','./app/static/{app,editor,manage}.js'],
  theme: {extend: {colors: {brand:'#3159dc'}, fontFamily: {sans:['Inter','sans-serif']}}},
  corePlugins: {preflight:false}
}
